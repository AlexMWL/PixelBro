/* ==========================================================================
   PixelBro // FRONTEND CONTROLLER, LIVE MULTI-DEVICE SYNC & SECURITY GATE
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
let activeChatId = localStorage.getItem("pixelbro_active_chat_id") || "chat-main";
let cachedRemoteDevices = [];
let hostPreviewingRemote = false;
const renderedMessageIds = new Set();
let highestRenderedMessageId = 0;
let lastSyncSignature = "";
let unreadNewMessagesCount = 0;
let currentServerBootId = null;
let isReloadingForRestart = false;

let hostCodeState = {
  formatted_code: "---- ----",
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
  warning_message: "Security Gate Armed: 10 attempts remaining before escalating lockout.",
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
  initGalleryControls();
  initMusicControls();
  initGuestCodeControls();
  initArchiveControls();
  initMessageMenu();
  initPreferencesPanel();
  initThemeSwitcher();
  try {
    localStorage.removeItem("pixelbro_device_token");
  } catch (_) {}

  await detectDeviceAndApplyMode();
  window.addEventListener("resize", applyResponsiveModeClass);
  const refitViewport = () => window.__applyViewportProfile && window.__applyViewportProfile();
  window.addEventListener("resize", refitViewport);
  window.addEventListener("orientationchange", () => setTimeout(refitViewport, 250));
  if (window.visualViewport) window.visualViewport.addEventListener("resize", refitViewport);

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
        ".chat-stream, .tab-view, .mobile-chat-drawer-body, .audit-log-box, .code-snippet-box, .hardware-notes-box, " +
          ".hud-deck, .chat-rail-tabs-list, .chat-archive-list, .modal-card, .catalog-pick-list, .live-trace-log, .pull-progress-box, " +
          ".quick-chips-bar, .msg-body pre, .role-sheet-body, textarea, select"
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
    initDeviceKey();
    await bootstrapAuthenticatedApp();
  }

  document.getElementById("chat-form").addEventListener("submit", onChatSubmit);
  document.getElementById("task-form").addEventListener("submit", onAddTask);
  document.getElementById("memory-form").addEventListener("submit", onAddMemory);
  document.getElementById("btn-refresh-briefing").addEventListener("click", onGenerateBriefing);

  const btnSanityFull = document.getElementById("btn-run-sanity-full");
  if (btnSanityFull) btnSanityFull.addEventListener("click", () => runSanityCheck(null));

  initModelsPage();

  const btnSaveGen = document.getElementById("btn-save-general-settings");
  if (btnSaveGen) btnSaveGen.addEventListener("click", saveGeneralSettingsFromUI);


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
  // Auth rides only on the HttpOnly cookie (sent automatically); no token is ever kept in page storage.
  const headers = Object.assign({}, options.headers || {});
  const savedSeal = localStorage.getItem("pixelbro_gate_seal");
  if (savedSeal) {
    headers["X-PixelBro-Gate-Seal"] = savedSeal;
  }
  const res = await fetch(
    url,
    Object.assign({ cache: "no-store" }, options, { headers, credentials: "same-origin" })
  );
  const headerBootId = res.headers.get("X-PixelBro-Boot-Id");
  if (headerBootId) {
    checkAndHandleServerBootId(headerBootId);
  }
  // Session expired or refused: the gate page signs a key-bound device straight back in.
  if (res.status === 401 && sessionCtx && sessionCtx.authenticated && !sessionCtx.is_host) {
    location.replace("/");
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
      localStorage.setItem("pixelbro_gate_seal", sessionCtx.gate_seal);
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

  // Unpaired / revoked: hand over to the server's Security Gate page (the app shell is paired-only).
  if (!sessionCtx.authenticated) {
    location.replace("/");
    return;
  }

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
    previewBtn.style.display = "inline-flex";
    previewBtn.addEventListener("click", () => {
      hostPreviewingRemote = !hostPreviewingRemote;
      previewBtn.querySelector("span").textContent = hostPreviewingRemote ? "Exit preview" : "Mobile preview";
      previewBtn.classList.toggle("is-active", hostPreviewingRemote);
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
  document.body.classList.toggle("remote-preview", hostPreviewingRemote && !isSmallScreen);
  document.body.classList.toggle("is-host", Boolean(sessionCtx.is_host));

  const badge = document.getElementById("device-mode-badge");
  if (badge) {
    if (!sessionCtx.authenticated) {
      badge.textContent = "UNPAIRED REMOTE";
    } else if (!sessionCtx.is_host) {
      badge.textContent = sessionCtx.can_access_admin
        ? `REMOTE ADMIN // ${sessionCtx.device_name}`
        : `REMOTE // ${sessionCtx.device_name}`;
    } else if (hostPreviewingRemote || isSmallScreen) {
      badge.textContent = "MOBILE / REMOTE VIEW";
    } else {
      badge.textContent = "HOST // M1 PRO";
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
      warnBox.style.background = "rgba(var(--danger-rgb),0.16)";
      warnBox.style.borderColor = "var(--red-bright)";
      warnBox.style.color = "var(--danger-text)";
      warnBox.innerHTML = `🚨 <strong>SECURITY GATE LOCKED (TIER ${g.cooldown_tier} COOLDOWN):</strong> Failed attempts: <b>${failed}</b>. Cooldown enforced globally across all networks/IPs.`;
    } else if (failed >= 10) {
      warnBox.style.background = "rgba(var(--danger-rgb),0.18)";
      warnBox.style.borderColor = "var(--red-bright)";
      warnBox.style.color = "var(--danger-text)";
      warnBox.innerHTML = `🚨 <strong>FINAL ATTEMPT WARNING (${rem} ATTEMPT LEFT):</strong> You have already reached ${failed} failed attempts. <b>1 more failed attempt</b> will immediately start <b>Tier ${nextTier} Cooldown (${escapeHtml(nextLabel)})</b>!`;
    } else if (failed > 0) {
      const isUrgent = rem <= 3;
      warnBox.style.background = isUrgent ? "rgba(var(--danger-rgb),0.15)" : "rgba(var(--amber-rgb),0.14)";
      warnBox.style.borderColor = isUrgent ? "var(--red-bright)" : "var(--amber-pin)";
      warnBox.style.color = isUrgent ? "var(--danger-text)" : "var(--amber-pin)";
      warnBox.innerHTML = `⚠️ <strong>ATTEMPTS WARNING:</strong> <b>${rem} attempt${rem === 1 ? "" : "s"} remaining</b> before Security Gate lockout (${failed}/10 failed attempts).`;
    } else {
      warnBox.style.background = "rgba(var(--amber-rgb),0.1)";
      warnBox.style.borderColor = "var(--amber-pin)";
      warnBox.style.color = "var(--amber-pin)";
      warnBox.innerHTML = `🛡️ <strong>SECURITY GATE ARMED:</strong> <b>10 attempts remaining</b> before lockout. After 10 failed attempts, each subsequent failed attempt escalates cooldown.`;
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
      submitBtn.textContent = `Cooldown active (${formatMmSs(g.cooldown_remaining_sec)})`;
    }
  } else {
    if (codeIn) codeIn.disabled = false;
    if (nameIn) nameIn.disabled = false;
    if (submitBtn && !submitBtn.dataset.submitting) {
      submitBtn.disabled = false;
      submitBtn.textContent = "Verify & pair device";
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
      return `<div style="padding:4px 0; border-bottom:1px solid var(--border-card);">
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
        localStorage.setItem("pixelbro_gate_seal", data.gate_seal);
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
    formatted_code: info.formatted_code || info.code || "---- ----",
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

/* ==================== ONE-TIME GUEST CODES (Host) ==================== */
let guestCodesArmedUntil = 0;
// The server keeps only salted hashes, so a new set's codes can be read exactly once (the regenerate
// response). Hold them in memory for this page only, never in storage; a reload hides them for good.
const revealedGuestCodes = new Map();

async function loadGuestCodes() {
  if (!sessionCtx.is_host) return;
  try {
    const r = await apiFetch("/api/v1/host/guest-codes");
    if (r.ok) renderGuestCodes((await r.json()).guest_codes || []);
  } catch (e) {}
}

function renderGuestCodes(codes) {
  const list = document.getElementById("guest-codes-list");
  if (!list) return;
  codes.forEach((c) => {
    if (c.formatted_code) revealedGuestCodes.set(c.id, c.formatted_code);
  });
  for (const id of [...revealedGuestCodes.keys()]) {
    if (!codes.some((c) => c.id === id)) revealedGuestCodes.delete(id);
  }
  const unused = codes.filter((c) => !c.used).length;
  const anyHiddenUnused = codes.some((c) => !c.used && !revealedGuestCodes.has(c.id));
  const notice = revealedGuestCodes.size
    ? `<div class="guest-code-notice is-fresh">Write these down or copy them now. They're stored only as salted hashes, so once you reload or leave this page they can't be shown again.</div>`
    : anyHiddenUnused
    ? `<div class="guest-code-notice">Codes are stored only as salted hashes and can't be shown again. If you no longer have them, generate a new set.</div>`
    : "";
  list.innerHTML = codes.length
    ? notice +
      codes
        .map((c) => {
          const shown = revealedGuestCodes.get(c.id);
          return `
      <div class="guest-code ${c.used ? "is-used" : ""}">
        <span class="guest-code-label">#${escapeHtml(String(c.label || ""))}</span>
        <span class="guest-code-digits ${shown ? "" : "is-hidden"}">${escapeHtml(shown || "•••• ••••")}</span>
        <span class="guest-code-meta">${
          c.used
            ? `Used by ${escapeHtml(c.used_by || "a device")} · ${escapeHtml(formatGalleryDate(c.used_at))}`
            : "Unused"
        }</span>
      </div>`;
        })
        .join("") +
      `<div class="guest-code-summary">${unused} of ${codes.length} still available</div>`
    : `<div class="gallery-empty">No guest codes yet.</div>`;
}

function initGuestCodeControls() {
  const btn = document.getElementById("btn-regenerate-guest-codes");
  if (!btn) return;
  btn.addEventListener("click", async () => {
    // Two taps: retiring unused codes can lock out someone who was about to use one
    if (Date.now() > guestCodesArmedUntil) {
      guestCodesArmedUntil = Date.now() + 4000;
      btn.textContent = "Tap again to replace all codes";
      setTimeout(() => { if (Date.now() > guestCodesArmedUntil) btn.textContent = "Generate new set"; }, 4100);
      return;
    }
    guestCodesArmedUntil = 0;
    btn.textContent = "Generate new set";
    const r = await apiFetch("/api/v1/host/guest-codes/regenerate", { method: "POST" });
    if (r.ok) {
      revealedGuestCodes.clear();
      renderGuestCodes((await r.json()).guest_codes || []);
    }
  });
}

async function loadHostVerificationCodeAndDevices() {
  loadGuestCodes();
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
      const fpEl = document.getElementById("dev-ca-fingerprint");
      if (fpEl) fpEl.textContent = codeData.ca_fingerprint || "—";
      const trustEl = document.getElementById("dev-trust-url");
      if (trustEl) trustEl.value = codeData.trust_url || "";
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
    container.innerHTML = `<div style="font-family:var(--font-mono); font-size:11px; color:var(--text-muted); padding:14px; background:var(--bg-deep); border:1px dashed var(--border-card); border-radius:var(--radius-md);">
      No remote devices paired yet. Open your LAN or Public IP URL on your phone, tablet, or laptop and enter the 8-digit Host Verification Code shown on the left.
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
              ${d.key_bound
                ? `<span class="chip-badge" style="color:var(--emerald-ok);" title="Login is locked to this device's unexportable key">🔐 Key-locked</span>`
                : `<span class="chip-badge" style="color:var(--amber-pin);" title="Locks to the device on its next HTTPS visit">Awaiting HTTPS key</span>`}
            </div>
            <div style="font-family:var(--font-mono); font-size:10px; color:var(--text-secondary); word-break:break-all;">
              Last IP: <code>${escapeHtml(d.last_ip || "Dynamic")}</code> • Session: <span style="color:var(--emerald-ok);">${d.key_bound ? "Key-signed, 20 min" : "Rotating cookie"}</span> • ID: ${escapeHtml(d.device_id)}
            </div>
          </div>

          <div class="device-card-actions">
            <div style="display:flex; align-items:center; gap:5px; font-family:var(--font-mono); font-size:11px; color:var(--amber-pin); background:rgba(var(--amber-rgb),0.08); border:1px solid rgba(var(--amber-rgb),0.35); border-radius:var(--radius-pill); padding:4px 10px;">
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
              style="padding:4px 10px; font-size:10px; border-color:var(--red-bright); color:var(--danger-text); border-radius:var(--radius-pill);"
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
  if (tabId === "tab-gallery") (musicState.kind === "music" ? loadMusic() : musicState.kind === "videos" ? loadVideos() : loadGallery());
  if (tabId === "tab-models") {
    loadMusicSettings();
    refreshModelsData();
  }
  if (tabId === "tab-settings") loadPreferencesPanel();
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
      btnRestartSide.querySelector(".rail-action-text").textContent = "Restarting…";
    }
    if (btnRestartHead) {
      btnRestartHead.disabled = true;
      btnRestartHead.querySelector("span").textContent = "Restarting…";
    }
    try {
      const r = await apiFetch("/api/v1/system/restart", { method: "POST" });
      if (!r.ok) {
        const data = await r.json().catch(() => ({}));
        alert(data.detail || "Restart denied.");
        if (btnRestartSide) {
          btnRestartSide.disabled = false;
          btnRestartSide.querySelector(".rail-action-text").textContent = "Restart server";
        }
        if (btnRestartHead) {
          btnRestartHead.disabled = false;
          btnRestartHead.querySelector("span").textContent = "Restart";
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
      btnConfirm.textContent = "Unloading memory…";
      try {
        const r = await apiFetch("/api/v1/system/shutdown", { method: "POST" });
        const data = await r.json();
        if (!r.ok) {
          alert(data.detail || "Shutdown denied.");
          btnConfirm.disabled = false;
          btnConfirm.textContent = "Unload memory & shut down";
          return;
        }
        renderShutdownScreen(data.message);
      } catch (err) {
        renderShutdownScreen("PixelBro server has powered off and released all Unified Memory.");
      }
    });
  }
}

function renderShutdownScreen(msg) {
  document.body.innerHTML = `
    <div style="height:100dvh; display:flex; align-items:center; justify-content:center; padding:24px; text-align:center;">
      <div style="max-width:480px; background:var(--surface-1); border:2px solid var(--red-core); border-radius:var(--radius-xl); padding:28px; box-shadow:0 0 40px rgba(var(--danger-rgb),0.3);">
        <div style="font-family:var(--font-mono); font-size:20px; font-weight:800; color:var(--red-bright); letter-spacing:2px; margin-bottom:10px;">
          ⏻ PixelBro OFFLINE
        </div>
        <p style="font-size:14px; color:var(--text-secondary); line-height:1.6; margin-bottom:14px;">
          ${escapeHtml(msg)}
        </p>
        <div style="font-family:var(--font-mono); font-size:11px; color:var(--amber-pin); background:var(--bg-deep); padding:12px; border-radius:var(--radius-md); border:1px solid var(--border-card);">
          To restart PixelBro on your MacBook Pro, run:<br/>
          <code>./start_pixelbro.sh</code>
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
  // The browser attaches the HttpOnly device cookie to the handshake itself.
  wsConn = new WebSocket(`${proto}//${location.host}/ws`);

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
          if (msg.data.metadata && msg.data.metadata.image_url) {
            galleryState.stale = true;
            if (isGalleryTabActive()) loadGallery();
          }
          if (msg.data.metadata && msg.data.metadata.audio_url && isGalleryTabActive() && musicState.kind === "music") {
            loadMusic();
          }
          if (msg.data.metadata && msg.data.metadata.video_url && isGalleryTabActive() && musicState.kind === "videos") {
            loadVideos();
          }
        }
      } else if (msg.type === "messages_truncated") {
        handleMessagesTruncated(msg.data || {});
      } else if (msg.type === "preferences_updated") {
        renderPreferencesPanel(msg.data || {});
      } else if (msg.type === "archive_updated") {
        archiveState.chats = (msg.data && msg.data.archived) || [];
        renderArchiveSection();
      } else if (msg.type === "guest_codes_updated") {
        if (sessionCtx.is_host) renderGuestCodes((msg.data && msg.data.guest_codes) || []);
      } else if (msg.type === "jobs_updated") {
        setJobs((msg.data && msg.data.jobs) || []);
      } else if (msg.type === "videos_updated") {
        if (msg.data && msg.data.deleted_video_id) removeVideo(msg.data.deleted_video_id);
      } else if (msg.type === "music_updated") {
        if (msg.data && msg.data.deleted_track_id) removeMusicTrack(msg.data.deleted_track_id);
      } else if (msg.type === "gallery_updated") {
        handleGalleryEvent(msg.data || {});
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
          localStorage.setItem("pixelbro_active_chat_id", activeChatId);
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
      } else if (msg.type === "models_storage_changed") {
        refreshModelsData();
      } else if (msg.type === "settings_updated") {
        currentSettings = msg.data;
        updateTopICHeaderModels();
        renderModelsPage();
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
      } else if (msg.type === "security_alert") {
        if (sessionCtx.is_host) showSecurityAlert(msg.data || {});
      } else if (msg.type === "device_revoked") {
        if (sessionCtx.is_host && msg.data && msg.data.devices) {
          renderPairedDevicesList(msg.data.devices);
        }
        if (!sessionCtx.is_host && msg.data && msg.data.device_id === sessionCtx.device_id) {
          sessionCtx.authenticated = false;
          location.replace("/");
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
  el.style.background = "var(--bg-deep)";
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
  updateModelsLiveState(data);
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
    scheduleTaskMemoryRefresh();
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

  if (Array.isArray(data.jobs)) setJobs(data.jobs);
  // Show/hide live neural bus activity banner in chat stream across all devices while PixelBro is working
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
      : `PixelBro Status: ${simpleStatusText}`;
  }
  document.body.classList.toggle("pixelbro-busy", isBusyState);

  // Several slots can be busy at once (e.g. a song and a standby reply), so light up all of them.
  const activeSlots = Array.isArray(data.active_slots) && data.active_slots.length ? data.active_slots : [data.active_slot];
  const heavy = Boolean(data.standby_active);
  const musicEngine = data.music_engine || {};
  ["main", "coding", "diffusion", "reasoning", "music", "video", "standby"].forEach((slot) => {
    const node = document.getElementById(`ic-node-${slot}`);
    const st = document.getElementById(`ic-status-${slot}`);
    if (!node || !st) return;
    const running = activeSlots.includes(slot);
    const isActive = running || (slot === "main" && !heavy && (data.active_slot === "none" || data.active_slot === "main"));
    node.classList.toggle("active-ic", isActive);
    node.classList.toggle("standby-armed", slot === "standby" && heavy && !running);
    let label = "STANDBY";
    if (running) label = slot === "standby" ? "ANSWERING" : "ACTIVE ON BUS";
    else if (slot === "main") label = heavy ? "UNLOADED" : "READY";
    else if (slot === "standby" && heavy) label = "COVERING CHAT";
    else if (slot === "music" && musicEngine.warm) label = "WARM";
    st.textContent = label;
  });
  const musicState2 = document.getElementById("ic-state-music");
  if (musicState2) {
    musicState2.textContent = activeSlots.includes("music")
      ? "Composing a song…"
      : musicEngine.warm
      ? "Loaded and idle (stops after 5 min)"
      : "Songs with sung lyrics (MLX)";
  }
  const videoState2 = document.getElementById("ic-state-video");
  if (videoState2) videoState2.textContent = activeSlots.includes("video") ? "Rendering a clip…" : "Short clips with sound (MLX)";
  const standbyState = document.getElementById("ic-state-standby");
  if (standbyState) {
    standbyState.textContent = activeSlots.includes("standby")
      ? "Answering a message now"
      : heavy
      ? "Handling chat until the main model is back"
      : "Covers chat during heavy tasks";
  }
  if (data.standby_model_id) {
    const sm = document.getElementById("ic-model-standby");
    if (sm) sm.textContent = data.standby_model_id;
  }
  const banner = document.getElementById("hud-mode-banner");
  if (banner) {
    banner.hidden = !heavy;
    if (heavy) {
      banner.innerHTML = `<strong>Heavy task:</strong> ${escapeHtml(data.heavy_task || "in progress")}. Main model unloaded; chat is covered by the standby model${
        data.standby_model_id ? ` (${escapeHtml(data.standby_model_id)})` : ""
      }.`;
    }
  }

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
        <div style="display:flex; justify-content:space-between; align-items:center; padding:7px 10px; background:var(--bg-deep); border:1px solid var(--red-dim); border-radius:var(--radius-sm); margin-bottom:6px; box-shadow:var(--shiny-specular);">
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
    if (urlBadge) urlBadge.textContent = `Host: http://127.0.0.1:${location.port || 6969}`;
    const restIn = document.getElementById("ios-rest-endpoint");
    const wsIn = document.getElementById("ios-ws-endpoint");
    const swiftPre = document.getElementById("swift-snippet");
    if (restIn) restIn.value = data.ios_endpoint;
    if (wsIn) wsIn.value = data.ws_endpoint;
    if (swiftPre && !swiftPre.dataset.populated) {
      swiftPre.dataset.populated = "1";
      swiftPre.textContent = `// Swift iOS Client -> PixelBro M1 Pro Server (cookie session)
// Pair once with POST /api/v1/auth/pair; URLSession's shared cookie store then keeps and rotates the
// HttpOnly device cookie automatically. Header / bearer tokens are not accepted.
import Foundation

struct PixelBroClient {
    static let baseURL = "${(data.ios_endpoint || "").replace("/api/v1/chat", "")}"

    static func sendPrompt(_ prompt: String, route: String = "auto") async throws -> [String: Any] {
        var req = URLRequest(url: URL(string: "\\(baseURL)/api/v1/chat")!)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpShouldHandleCookies = true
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
  const savedExpanded = localStorage.getItem("pixelbro_chat_rail_expanded") === "1";
  if (rail && savedExpanded) {
    rail.classList.add("expanded");
    if (slideArrow) slideArrow.textContent = "«";
  }

  if (slideBtn && rail) {
    slideBtn.addEventListener("click", () => {
      const isExpanded = rail.classList.toggle("expanded");
      localStorage.setItem("pixelbro_chat_rail_expanded", isExpanded ? "1" : "0");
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
        localStorage.setItem("pixelbro_active_chat_id", activeChatId);
      }
    }
    renderChatThreadsBar();
  } catch (e) {}
  if (sessionCtx.is_host) loadArchivedChats();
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
      const fullLabel = c.title || "Chat";
      const ownerLabel =
        c.chat_id === "chat-main" ? "Shared channel" : `${c.owner_username || c.owner_name || "User"}${isMyLock ? " (you)" : ""}`;
      const tooltipText = isEphemeral
        ? `${escapeHtml(fullLabel)} · ${escapeHtml(ownerLabel)} — Private / RAM Only (No persistent memory)`
        : `${escapeHtml(fullLabel)} · ${escapeHtml(ownerLabel)}${isLocked ? " — Locked" : ""}`;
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
          <span class="chat-tab-text">
            <span class="chat-tab-full-name">${escapeHtml(fullLabel)}</span>
            <span class="chat-tab-owner">${escapeHtml(ownerLabel)}</span>
          </span>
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
  localStorage.setItem("pixelbro_active_chat_id", activeChatId);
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
    localStorage.setItem("pixelbro_active_chat_id", activeChatId);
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
  localStorage.setItem("pixelbro_active_chat_id", activeChatId);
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
    localStorage.setItem("pixelbro_active_chat_id", activeChatId);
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
    let badgeText = "💬 PixelBro // NEURAL CHANNEL";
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

/* ==================== JOB ACTIVITY ALERTS ==================== */
// One alert per running generation job (image, song, video, reasoning, coding) and per standby reply,
// stacked at the bottom of the screen, newest on top. Jobs live on the server, so the alerts come back
// after a reload or on any other device; progress ticks locally between server updates.
// Alerts the person tucked away become small bubbles on the left (remembered on this device per job)
const jobsState = { jobs: [], receivedAt: 0, minimized: new Set(loadMinimizedJobs()) };

function loadMinimizedJobs() {
  try {
    return JSON.parse(localStorage.getItem("pixelbro_minimized_jobs") || "[]");
  } catch (e) {
    return [];
  }
}

function saveMinimizedJobs() {
  try {
    localStorage.setItem("pixelbro_minimized_jobs", JSON.stringify([...jobsState.minimized]));
  } catch (e) {}
}
const JOB_ICONS = { video: "🎬", music: "🎵", diffusion: "🎨", reasoning: "🔬", coding: "💻", standby: "🛟" };

function setJobs(list) {
  jobsState.jobs = Array.isArray(list) ? list : [];
  jobsState.receivedAt = Date.now();
  // Forget tucked-away jobs that no longer exist
  const live = new Set(jobsState.jobs.map((j) => j.id));
  const before = jobsState.minimized.size;
  jobsState.minimized.forEach((id) => { if (!live.has(id)) jobsState.minimized.delete(id); });
  if (jobsState.minimized.size !== before) saveMinimizedJobs();
  renderJobAlerts();
}

function jobProgressNow(j) {
  if (j.status === "done") return 1;
  if (j.status !== "working" || !j.estimate_sec) return null;
  const elapsed = (j.elapsed_sec || 0) + (Date.now() - jobsState.receivedAt) / 1000;
  return Math.min(0.97, elapsed / j.estimate_sec);
}

function formatRemaining(sec) {
  if (sec <= 45) return "Less than a minute left";
  const m = Math.round(sec / 60);
  return `About ${m} min left`;
}

function positionJobStack(stack) {
  // Sit just above the message box on the chat screen, or above the tab bar elsewhere
  const composer = document.querySelector("#tab-command.active-tab .composer-dock");
  const bar = document.querySelector(".remote-companion-bar");
  let bottom = 16;
  if (composer && composer.offsetParent) bottom = window.innerHeight - composer.getBoundingClientRect().top + 10;
  else if (bar && bar.offsetParent) bottom = window.innerHeight - bar.getBoundingClientRect().top + 10;
  stack.style.bottom = `${Math.max(8, Math.round(bottom))}px`;
}

function renderJobBubbles() {
  let dock = document.getElementById("job-bubble-dock");
  const tucked = jobsState.jobs.filter((j) => jobsState.minimized.has(j.id));
  if (!tucked.length) {
    if (dock) dock.remove();
    return;
  }
  if (!dock) {
    dock = document.createElement("div");
    dock.id = "job-bubble-dock";
    dock.className = "job-bubble-dock";
    dock.addEventListener("click", (e) => {
      const b = e.target.closest("[data-expand-job]");
      if (!b) return;
      jobsState.minimized.delete(b.dataset.expandJob);
      saveMinimizedJobs();
      renderJobAlerts();
    });
    document.body.appendChild(dock);
  }
  dock.innerHTML = [...tucked]
    .reverse()
    .map((j) => {
      const p = jobProgressNow(j);
      const deg = p == null ? 0 : Math.round(p * 360);
      const state = j.status === "failed" ? "is-failed" : j.status === "done" ? "is-done" : p == null ? "is-indeterminate" : "";
      const tip = `${j.label}${j.profile_name ? ` for ${j.profile_name}` : ""}: ${j.status === "done" ? "done" : j.stage || "working"}`;
      return `
        <button type="button" class="job-bubble ${state}" data-expand-job="${escapeHtml(j.id)}" style="--p:${deg}deg" title="${escapeHtml(tip)}" aria-label="${escapeHtml(tip)}. Tap to expand.">
          <span class="job-bubble-icon">${j.status === "done" ? "✓" : JOB_ICONS[j.kind] || "⚙️"}</span>
        </button>`;
    })
    .join("");
  positionJobStack(dock);
}

function renderJobAlerts() {
  let stack = document.getElementById("job-alert-stack");
  const jobs = jobsState.jobs.filter((j) => !jobsState.minimized.has(j.id));
  renderJobBubbles();
  if (!jobs.length) {
    if (stack) stack.remove();
    return;
  }
  if (!stack) {
    stack = document.createElement("div");
    stack.id = "job-alert-stack";
    stack.className = "job-alert-stack";
    stack.setAttribute("aria-live", "polite");
    stack.addEventListener("click", (e) => {
      const close = e.target.closest("[data-minimize-job]");
      if (close) {
        e.stopPropagation();
        jobsState.minimized.add(close.dataset.minimizeJob);
        saveMinimizedJobs();
        renderJobAlerts();
        return;
      }
      const card = e.target.closest("[data-job-chat]");
      if (card && card.dataset.jobChat) {
        switchTab("tab-command");
        window.switchActiveChat(card.dataset.jobChat);
      }
    });
    document.body.appendChild(stack);
  }
  const drift = (Date.now() - jobsState.receivedAt) / 1000;
  // Newest first, so a standby reply that starts during a long job sits on top of it
  stack.innerHTML = [...jobs]
    .reverse()
    .map((j) => {
      const who = j.profile_name ? ` for ${escapeHtml(j.profile_name)}` : "";
      const title = j.title ? `<span class="job-title">${escapeHtml(j.title)}</span>` : "";
      let bar = "";
      let note = escapeHtml(j.stage || "");
      if (j.status === "done") {
        bar = `<div class="job-bar"><span style="width:100%"></span></div>`;
        note = "Done ✓";
      } else if (j.status === "failed") {
        bar = `<div class="job-bar is-failed"><span style="width:100%"></span></div>`;
        note = "Didn't finish. See the chat for details.";
      } else if (j.status === "queued") {
        bar = `<div class="job-bar is-indeterminate"><span></span></div>`;
      } else if (j.estimate_sec) {
        const elapsed = (j.elapsed_sec || 0) + drift;
        const pct = Math.min(97, Math.round((elapsed / j.estimate_sec) * 100));
        const left = j.estimate_sec - elapsed;
        bar = `<div class="job-bar"><span style="width:${pct}%"></span></div>`;
        note += ` · ${left > 0 ? formatRemaining(left) : "Taking a little longer than usual…"}`;
      } else {
        bar = `<div class="job-bar is-indeterminate"><span></span></div>`;
      }
      return `
        <div class="job-alert job-${escapeHtml(j.status)}" ${j.chat_id ? `data-job-chat="${escapeHtml(j.chat_id)}" role="button"` : ""}>
          <div class="job-head">
            <span class="job-icon">${JOB_ICONS[j.kind] || "⚙️"}</span>
            <span class="job-label">${escapeHtml(j.label)}${who}</span>
            ${title}
            <button type="button" class="job-min-btn" data-minimize-job="${escapeHtml(j.id)}" title="Tuck away" aria-label="Tuck this alert into a bubble">–</button>
          </div>
          ${bar}
          <div class="job-note">${note}</div>
        </div>`;
    })
    .join("");
  positionJobStack(stack);
  layoutJobBubbles();
}

// Bubbles sit at the bottom-left; if the alert stack spans that spot (phones), they move up above it
function layoutJobBubbles() {
  const dock = document.getElementById("job-bubble-dock");
  if (!dock) return;
  positionJobStack(dock);
  const stack = document.getElementById("job-alert-stack");
  if (!stack) return;
  const s = stack.getBoundingClientRect();
  const d = dock.getBoundingClientRect();
  if (d.right > s.left && d.left < s.right) {
    dock.style.bottom = `${Math.round(window.innerHeight - s.top + 10)}px`;
  }
}

setInterval(() => {
  if (jobsState.jobs.length) renderJobAlerts();
}, 1000);
window.addEventListener("resize", () => {
  const stack = document.getElementById("job-alert-stack");
  if (stack) positionJobStack(stack);
  layoutJobBubbles();
});

function updateLiveActivityBanner(busState, lastEvent) {
  const stream = document.getElementById("chat-stream");
  if (!stream) return;
  let banner = document.getElementById("live-bus-activity-card");
  // Generation jobs have their own alerts at the bottom of the screen; the in-chat banner is for quick replies
  if (jobsState.jobs.some((j) => j.status === "working" || j.status === "queued")) {
    if (banner) banner.remove();
    return;
  }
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
    banner.className = "msg-card assistant-msg bus-activity-card";
    stream.appendChild(banner);
  }
  banner.innerHTML = `
    <div class="bus-activity-line">
      <span class="pulse-dot"></span>
      <strong>⚡ PixelBro ACTIVE ON BUS [${escapeHtml(busState)}]:</strong>
      <span class="bus-activity-event">${escapeHtml(lastEvent || "Processing neural handoff...")}</span>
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
    document.querySelectorAll(".edit-regen-placeholder").forEach((el) => el.remove());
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
  // Hooks for the long-press / right-click message menu
  if (msg.id) div.dataset.messageId = String(msg.id);
  div.dataset.role = msg.role || "";
  if (isUser && meta.profile_id && meta.profile_id === (sessionCtx.profile_id || "usr-host")) div.dataset.mine = "1";
  div._rawContent = msg.content || "";
  div._routeOverride = meta.route_override || "auto";
  const myRating = msg.my_feedback ? msg.my_feedback.rating : 0;
  if (myRating) div.dataset.rating = String(myRating);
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
      <div style="margin-top:8px; padding:7px 12px; background:rgba(var(--amber-rgb),0.12); border:1px solid var(--amber-pin); border-radius:var(--radius-sm); font-family:var(--font-mono); font-size:11px; color:var(--amber-pin); box-shadow:var(--shiny-specular);">
        ${actionBadges}
      </div>`;
    scheduleTaskMemoryRefresh();
  }
  if (Array.isArray(meta.learned_traits_added) && meta.learned_traits_added.length > 0) {
    extraHtml += `
      <div style="margin-top:8px; padding:7px 12px; background:rgba(var(--ok-rgb),0.08); border:1px solid var(--emerald-ok); border-radius:var(--radius-sm); font-family:var(--font-mono); font-size:11px; color:var(--emerald-ok); box-shadow:var(--shiny-specular);">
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

  if (meta.standby) {
    extraHtml += `<div class="standby-note">⏳ Answered by the standby model${
      meta.model_id ? ` (${escapeHtml(meta.model_id)})` : ""
    } while PixelBro finishes ${escapeHtml(meta.heavy_task || "a heavy task")}. The full model is back when it's done.</div>`;
  }
  if (meta.video_deleted) {
    extraHtml += `<div class="image-deleted-note">Video deleted from the gallery.</div>`;
  } else if (meta.video_url) {
    extraHtml += videoCardHtml({
      url: meta.video_url,
      poster_url: meta.poster_url,
      title: meta.video_title,
      prompt: meta.video_prompt,
      duration_sec: meta.video_duration,
    });
  }
  if (meta.audio_deleted) {
    extraHtml += `<div class="image-deleted-note">Song deleted from the gallery.</div>`;
  } else if (meta.audio_url) {
    extraHtml += songCardHtml({
      url: meta.audio_url,
      title: meta.song_title,
      caption: meta.song_style,
      lyrics: meta.song_lyrics,
      duration_sec: meta.song_duration,
    });
  }
  if (meta.image_deleted) {
    extraHtml += `<div class="image-deleted-note">Image deleted from the gallery.</div>`;
  } else if (meta.image_url) {
    extraHtml += `
      <div class="generated-img-wrap">
        <img src="${escapeHtml(meta.image_url)}" alt="Generated by PixelBro Diffusion Specialist" />
      </div>
      <div style="margin-top:8px;">
        <button type="button" class="btn-outline" style="padding:4px 10px; font-size:10px;" data-regen-prompt="${escapeHtml(meta.translated_prompt || "Regenerate the previous image with a fresh perspective")}" onclick="regenerateImageFromCard(this)">
          🔄 REGENERATE IMAGE
        </button>
      </div>`;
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
      <span class="msg-meta-right">${escapeHtml(speedStr + timeStr)}<span class="msg-rating">${ratingBadgeHtml(myRating)}</span></span>
    </div>
    <div class="msg-body">${formatMarkdownLite(msg.content)}</div>
    ${extraHtml}
  `;
  stream.appendChild(div);
  // Keep an edit's "regenerating" placeholder below the re-sent prompt
  const regenPlaceholder = stream.querySelector(".edit-regen-placeholder");
  if (regenPlaceholder && isUser) stream.appendChild(regenPlaceholder);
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
  btn.classList.add("is-sending");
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
    btn.classList.remove("is-sending");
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
  try {
    const [mr, sr] = await Promise.all([apiFetch("/api/v1/music"), apiFetch("/api/v1/models/storage")]);
    if (mr.ok) modelsState.music = { installed: Boolean((await mr.json()).installed) };
    if (sr.ok) modelsState.storage = await sr.json();
  } catch (e) {}

  updateTopICHeaderModels();
  renderModelsPage();
  renderGeneralSettingsForm();
  resumeDownloadIfRunning();
}

function updateTopICHeaderModels() {
  if (!currentSettings || !currentSettings.models) return;
  ["main", "coding", "diffusion", "reasoning", "music", "video", "standby"].forEach((slot) => {
    const el = document.getElementById(`ic-model-${slot}`);
    if (el && currentSettings.models[slot]) {
      el.textContent = currentSettings.models[slot].model_id;
    }
  });
}

function renderGeneralSettingsForm() {
  if (!currentSettings || !(sessionCtx.is_host || sessionCtx.can_access_admin)) return;
  document.getElementById("cfg-assistant-name").value = currentSettings.assistant_name || "PixelBro";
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
  appendLiveTrace("CORE_CONFIG_SAVED", "Updated PixelBro persona & Unified Memory unload/reload policy");
}

/* ==================== MODELS PAGE ==================== */
// One card per job, a sheet to change a job's model (saves immediately), downloads with a progress bar,
// and health-check results. Technical runtime settings live under "Advanced" in each sheet.
const ROLE_META = [
  { key: "main", icon: "🧠", name: "Main assistant", job: "Talks with you, hands work to the specialists below, and explains errors." },
  { key: "coding", icon: "💻", name: "Coding", job: "Writes and reviews code. Loaded only while it's working." },
  { key: "reasoning", icon: "🔬", name: "Deep reasoning", job: "Careful step-by-step logic, math and planning." },
  { key: "diffusion", icon: "🎨", name: "Images", job: "Creates images from your descriptions." },
  { key: "music", icon: "🎵", name: "Music", job: "Writes and sings songs with lyrics." },
  { key: "video", icon: "🎬", name: "Video", job: "Makes short video clips with matching sound." },
  { key: "standby", icon: "🛟", name: "Standby chat", job: "Answers other devices while a big job has the main assistant unloaded." },
];
const TESTABLE_ROLES = ["main", "coding", "reasoning", "diffusion", "standby"];
const modelsState = {
  telemetry: null, music: null, storage: null, health: {}, healthDetail: {}, sheetRole: null,
  pulling: null, removeArmed: null, testing: new Set(),
};

function roleMeta(key) {
  return ROLE_META.find((r) => r.key === key) || { key, icon: "•", name: key, job: "" };
}

function normalizeModelTag(name) {
  return String(name || "").replace(/:latest$/, "");
}

function installedOllamaMap() {
  const map = new Map();
  ((catalogData && catalogData.installed_ollama_models) || []).forEach((m) => map.set(normalizeModelTag(m.name), m));
  return map;
}

function findCatalogEntry(modelId, role) {
  const recs = (catalogData && catalogData.recommended) || {};
  const own = role ? (recs[role] || []).find((r) => r.id === modelId) : null;
  if (own) return own;
  for (const list of Object.values(recs)) {
    const hit = (list || []).find((r) => r.id === modelId);
    if (hit) return hit;
  }
  return null;
}

function formatGb(gb) {
  return typeof gb === "number" && gb > 0 ? `${gb < 1 ? gb.toFixed(1) : Math.round(gb * 10) / 10} GB` : "";
}

// Which store a job's models live in: Ollama (chat jobs), Hugging Face cache (images), ACE-Step (music)
function roleKind(role) {
  return role === "diffusion" ? "diffusion" : role === "music" ? "music" : role === "video" ? "video" : "ollama";
}

function storageEntry(kind, id) {
  return (((modelsState.storage || {})[kind]) || []).find((m) => m.id === id) || null;
}

// true / false, or null when unknown (e.g. a custom image model the server hasn't listed)
function isDownloaded(kind, id) {
  if (kind === "ollama") return installedOllamaMap().has(normalizeModelTag(id));
  const e = storageEntry(kind, id);
  return e ? Boolean(e.downloaded) : null;
}

// Where a role's current model stands: downloaded? loaded in memory? working right now?
function roleStatus(role) {
  const cfg = (currentSettings && currentSettings.models && currentSettings.models[role]) || {};
  const t = modelsState.telemetry || {};
  const active = Array.isArray(t.active_slots) ? t.active_slots : [];
  const resident = (t.resident_models || []).map((m) => normalizeModelTag(m.name));
  const chips = [];
  let needsDownload = false;

  if (role === "video") {
    const dl = isDownloaded("video", cfg.model_id);
    if (dl === false) {
      chips.push({ kind: "warn", text: "Not downloaded" });
      needsDownload = true;
    } else if (dl) chips.push({ kind: "ok", text: "Downloaded" });
    if (active.includes("video")) chips.push({ kind: "live", text: "Rendering now" });
  } else if (role === "music") {
    const installed = modelsState.music ? modelsState.music.installed : null;
    const dl = isDownloaded("music", cfg.model_id);
    if (installed === false) chips.push({ kind: "warn", text: "ACE-Step not installed" });
    else if (dl === false) {
      chips.push({ kind: "warn", text: "Not downloaded" });
      needsDownload = true;
    } else if (dl) chips.push({ kind: "ok", text: "Downloaded" });
    if (active.includes("music")) chips.push({ kind: "live", text: "Composing now" });
    else if (t.music_engine && t.music_engine.warm) chips.push({ kind: "live", text: "Loaded" });
  } else if (role === "diffusion") {
    const dl = cfg.provider === "builtin_synth" ? true : isDownloaded("diffusion", cfg.model_id);
    if (cfg.provider === "builtin_synth") chips.push({ kind: "ok", text: "Built in" });
    else if (dl === false) {
      chips.push({ kind: "warn", text: "Not downloaded" });
      needsDownload = true;
    } else if (dl) chips.push({ kind: "ok", text: "Downloaded" });
    if (active.includes("diffusion")) chips.push({ kind: "live", text: "Drawing now" });
  } else if (cfg.provider === "llama_cpp") {
    chips.push(cfg.gguf_path ? { kind: "ok", text: "Local file" } : { kind: "warn", text: "No .gguf file set" });
    if (active.includes(role)) chips.push({ kind: "live", text: "Working now" });
  } else {
    const downloaded = installedOllamaMap().has(normalizeModelTag(cfg.model_id));
    needsDownload = !downloaded;
    chips.push(downloaded ? { kind: "ok", text: "Downloaded" } : { kind: "warn", text: "Not downloaded" });
    if (active.includes(role)) chips.push({ kind: "live", text: role === "standby" ? "Answering now" : "Working now" });
    else if (resident.includes(normalizeModelTag(cfg.model_id))) chips.push({ kind: "live", text: "Loaded" });
  }
  if (role === "standby" && t.standby_active && !active.includes("standby")) chips.push({ kind: "live", text: "Covering chat" });
  if (role === "main" && t.standby_active) chips.push({ kind: "info", text: "Unloaded for a big job" });

  const h = modelsState.health[role];
  if (modelsState.testing.has(role)) chips.push({ kind: "info", text: "Testing…" });
  else if (h && h.model_id === cfg.model_id) chips.push(h.ok ? { kind: "ok", text: "Test passed" } : { kind: "bad", text: "Test failed" });
  return { cfg, chips, needsDownload };
}

function chipsHtml(chips) {
  return chips.map((c) => `<span class="state-chip state-${c.kind}">${escapeHtml(c.text)}</span>`).join("");
}

function renderModelsPage() {
  const grid = document.getElementById("role-grid");
  if (!grid || !currentSettings || !catalogData) return;
  const installed = installedOllamaMap();

  grid.innerHTML = ROLE_META.map((rm) => {
    const { cfg, chips, needsDownload } = roleStatus(rm.key);
    const entry = findCatalogEntry(cfg.model_id, rm.key);
    const stored = storageEntry(roleKind(rm.key), cfg.model_id);
    const size = stored && stored.size_bytes
      ? formatGb(stored.size_bytes / 1024 ** 3)
      : entry
      ? formatGb(entry.size_gb)
      : formatGb(((installed.get(normalizeModelTag(cfg.model_id)) || {}).size || 0) / 1024 ** 3);
    return `
      <article class="role-card${needsDownload ? " needs-attention" : ""}" data-role="${rm.key}">
        <div class="role-card-top">
          <span class="role-icon" aria-hidden="true">${rm.icon}</span>
          <div class="role-card-heading">
            <div class="role-name">${escapeHtml(rm.name)}</div>
            <div class="role-job">${escapeHtml(rm.job)}</div>
          </div>
        </div>
        <div class="role-current">
          <div class="role-model-name">${escapeHtml(entry ? entry.name : cfg.model_id || "Not set")}</div>
          <div class="role-model-id">${escapeHtml(cfg.model_id || "")}${size ? ` · ${escapeHtml(size)}` : ""}</div>
        </div>
        <div class="role-chips" id="role-chips-${rm.key}">${chipsHtml(chips)}</div>
        <div class="role-actions">
          <button type="button" class="btn-crimson" data-change-role="${rm.key}">Change</button>
          ${
            needsDownload
              ? `<button type="button" class="btn-outline" data-download-role="${rm.key}" ${modelsState.pulling ? "disabled" : ""}>${
                  modelsState.pulling && modelsState.pulling.id === cfg.model_id ? `Downloading ${modelsState.pulling.pct ?? 0}%` : "Download"
                }</button>`
              : TESTABLE_ROLES.includes(rm.key)
              ? `<button type="button" class="btn-outline" data-test-role="${rm.key}" ${modelsState.testing.has(rm.key) ? "disabled" : ""}>Test</button>`
              : ""
          }
        </div>
      </article>`;
  }).join("");

  renderInstalledOllamaModels();
  renderModelsSummary();
  renderHealthList();
  const notesBox = document.getElementById("hardware-notes-box");
  if (notesBox && catalogData.hardware) notesBox.textContent = catalogData.hardware.architecture_notes;
  if (modelsState.sheetRole) renderRoleSheet(modelsState.sheetRole, { keepScroll: true });
}

// Telemetry ticks only refresh the status chips, so nothing the user is looking at jumps around.
function updateModelsLiveState(data) {
  modelsState.telemetry = data;
  if (!currentSettings || !catalogData) return;
  ROLE_META.forEach((rm) => {
    const el = document.getElementById(`role-chips-${rm.key}`);
    if (el) {
      const html = chipsHtml(roleStatus(rm.key).chips);
      if (el.innerHTML !== html) el.innerHTML = html;
    }
  });
  renderModelsSummary();
}

function renderModelsSummary() {
  const el = document.getElementById("models-summary");
  if (!el || !currentSettings) return;
  const downloaded = ((catalogData && catalogData.installed_ollama_models) || []).length;
  const t = modelsState.telemetry || {};
  const loaded = (t.resident_models || []).length;
  const missing = ROLE_META.filter((rm) => roleStatus(rm.key).needsDownload).length;
  const parts = [`${ROLE_META.length} jobs`, `${downloaded} model${downloaded === 1 ? "" : "s"} downloaded`, `${loaded} loaded in memory now`];
  if (missing) parts.push(`${missing} need${missing === 1 ? "s" : ""} a download`);
  el.textContent = parts.join(" · ");
}

const KIND_LABEL = { ollama: "Chat", diffusion: "Images", music: "Music", video: "Video" };

// Every model the page knows about, across all three stores, downloaded ones first.
function storageRows() {
  const models = (currentSettings && currentSettings.models) || {};
  const rows = [];
  ((catalogData && catalogData.installed_ollama_models) || []).forEach((m) => {
    const tag = normalizeModelTag(m.name);
    rows.push({ kind: "ollama", id: tag, size_bytes: m.size || 0, downloaded: true });
  });
  const st = modelsState.storage || {};
  (st.diffusion || []).filter((m) => !m.builtin).forEach((m) => rows.push({ kind: "diffusion", ...m }));
  const musicRecs = (((catalogData && catalogData.recommended) || {}).music || []).map((r) => r.id);
  (st.music || []).filter((m) => m.downloaded || musicRecs.includes(m.id)).forEach((m) => rows.push({ kind: "music", ...m }));
  (st.video || []).forEach((m) => rows.push({ kind: "video", ...m }));
  rows.forEach((r) => {
    r.usedBy = ROLE_META.filter((rm) => roleKind(rm.key) === r.kind && models[rm.key] && normalizeModelTag(models[rm.key].model_id) === r.id).map((rm) => rm.name);
    const entry = findCatalogEntry(r.id, r.kind === "ollama" ? null : r.kind);
    r.name = entry ? entry.name : r.id;
    r.expectedGb = entry ? entry.size_gb : null;
  });
  return rows.sort((a, b) => Number(b.downloaded) - Number(a.downloaded));
}

function renderInstalledOllamaModels() {
  if (!catalogData) return;
  const rows = storageRows();
  const onDisk = rows.filter((r) => r.downloaded);
  const total = onDisk.reduce((a, r) => a + (r.size_bytes || 0), 0) / 1024 ** 3;
  const cntEl = document.getElementById("installed-ollama-count");
  if (cntEl) cntEl.textContent = `${onDisk.length} ON DISK · ${total.toFixed(1)} GB`;
  const box = document.getElementById("installed-models-list");
  if (!box) return;
  if (!rows.length) {
    box.innerHTML = `<div class="installed-empty">Nothing downloaded yet. Pick a model for a job above and choose Download.</div>`;
    return;
  }
  box.innerHTML = rows
    .map((r) => {
      const key = `${r.kind}:${r.id}`;
      const pulling = modelsState.pulling && modelsState.pulling.id === r.id && modelsState.pulling.kind === r.kind;
      let action;
      if (pulling) action = `<button type="button" class="btn-outline" disabled>Downloading ${modelsState.pulling.pct ?? 0}%</button>`;
      else if (!r.downloaded)
        action = `<button type="button" class="btn-outline" data-download-kind="${r.kind}" data-download-id="${escapeHtml(r.id)}" ${modelsState.pulling ? "disabled" : ""}>Download now</button>`;
      // Video has a single model: it can be removed even while selected (the server refuses only mid-render)
      else if (r.usedBy.length && r.kind !== "video") action = `<button type="button" class="btn-outline" disabled title="Switch the job to another model first">In use</button>`;
      else
        action = `<button type="button" class="btn-outline btn-danger" data-remove-kind="${r.kind}" data-remove-id="${escapeHtml(r.id)}">${
          modelsState.removeArmed === key ? "Tap again to remove" : "Remove"
        }</button>`;
      const size = r.downloaded ? formatGb((r.size_bytes || 0) / 1024 ** 3) : r.expectedGb ? `about ${formatGb(r.expectedGb)}` : "";
      return `
        <div class="installed-row${r.downloaded ? "" : " not-downloaded"}">
          <div class="installed-main">
            <div class="installed-name">${escapeHtml(r.name)}</div>
            <div class="installed-meta">${escapeHtml([KIND_LABEL[r.kind], r.id !== r.name ? r.id : "", size, r.downloaded ? "" : "not downloaded"].filter(Boolean).join(" · "))}</div>
            ${r.usedBy.length ? `<div class="installed-uses">${r.usedBy.map((n) => `<span class="state-chip state-ok">${escapeHtml(n)}</span>`).join("")}</div>` : ""}
          </div>
          <div class="installed-action">${action}</div>
        </div>`;
    })
    .join("");
}

/* ---------- Change-model sheet ---------- */
function sheetOptions(role) {
  const cfg = (currentSettings.models || {})[role] || {};
  const recs = ((catalogData.recommended || {})[role] || []).slice();
  const installed = installedOllamaMap();
  const isText = !["diffusion", "music", "video"].includes(role);
  const options = recs.map((r) => ({ ...r, group: "suggested" }));
  if (isText) {
    installed.forEach((m, tag) => {
      if (!options.some((o) => o.id === tag)) {
        const known = findCatalogEntry(tag);
        options.push({
          id: tag,
          name: known ? known.name : tag,
          backend: "ollama",
          size_gb: (m.size || 0) / 1024 ** 3,
          speed_estimate: known ? known.speed_estimate : "",
          description: known ? known.description : "Already downloaded on this Mac.",
          badge: "",
          group: "downloaded",
        });
      }
    });
  }
  if (cfg.model_id && !options.some((o) => o.id === cfg.model_id)) {
    options.unshift({ id: cfg.model_id, name: cfg.model_id, backend: cfg.provider, size_gb: null, description: "Custom choice.", badge: "", group: "suggested" });
  }
  return options;
}

function optionHtml(role, o, cfg) {
  const kind = roleKind(role);
  const isCurrent = o.id === cfg.model_id;
  const builtin = o.backend === "builtin_synth";
  const dl = builtin ? true : isDownloaded(kind, o.id);
  const pulling = modelsState.pulling && modelsState.pulling.id === o.id;
  const removeKey = `${kind}:${o.id}`;
  const meta = [formatGb(o.size_gb), o.speed_estimate, builtin ? "Built in" : dl === true ? "Downloaded" : dl === false ? "Not downloaded" : ""]
    .filter(Boolean)
    .join(" · ");
  const data = `data-option-id="${escapeHtml(o.id)}" data-option-backend="${escapeHtml(o.backend || "")}"`;
  const busy = Boolean(modelsState.pulling);
  const actions = [];
  if (pulling) actions.push(`<button type="button" class="btn-outline" disabled>Downloading ${modelsState.pulling.pct ?? 0}%</button>`);
  else if (isCurrent) {
    actions.push(`<span class="option-current">✓ In use</span>`);
    if (dl === false) actions.push(`<button type="button" class="btn-crimson" data-option-act="download" ${data} ${busy ? "disabled" : ""}>Download now</button>`);
  } else if (dl === false) {
    actions.push(`<button type="button" class="btn-crimson" data-option-act="download-use" ${data} ${busy ? "disabled" : ""}>Download &amp; use</button>`);
    if (kind === "diffusion" || kind === "music")
      actions.push(`<button type="button" class="btn-link" data-option-act="use" ${data}>Use now, download on first use</button>`);
  } else {
    actions.push(`<button type="button" class="btn-crimson" data-option-act="use" ${data}>Use this</button>`);
    if (dl === true && !builtin)
      actions.push(`<button type="button" class="btn-link btn-link-danger" data-option-act="remove" ${data}>${modelsState.removeArmed === removeKey ? "Tap again to remove" : "Remove"}</button>`);
  }
  return `
    <div class="model-option${isCurrent ? " is-current" : ""}">
      <div class="model-option-main">
        <div class="model-option-name">${escapeHtml(o.name)}${o.badge ? ` <span class="model-option-badge">${escapeHtml(o.badge)}</span>` : ""}</div>
        ${meta ? `<div class="model-option-meta">${escapeHtml(meta)}</div>` : ""}
        ${o.description ? `<div class="model-option-desc">${escapeHtml(o.description)}</div>` : ""}
      </div>
      <div class="model-option-action">${actions.join("")}</div>
    </div>`;
}

function advancedHtml(role, cfg) {
  if (role === "music" || role === "video") return "";
  if (role === "diffusion") {
    return `
      <details class="sheet-advanced">
        <summary>Advanced</summary>
        <div class="sheet-form-grid">
          <label>Runtime
            <select class="form-select" data-adv="provider">
              <option value="diffusion_mps" ${cfg.provider === "diffusion_mps" ? "selected" : ""}>Apple Metal (Diffusers)</option>
              <option value="builtin_synth" ${cfg.provider === "builtin_synth" ? "selected" : ""}>Built-in renderer (no download)</option>
            </select>
          </label>
          <label>Steps <input type="number" class="form-input" data-adv="steps" min="1" max="100" value="${cfg.steps ?? 4}" /></label>
          <label>Guidance <input type="number" class="form-input" data-adv="guidance_scale" step="0.5" min="0" max="20" value="${cfg.guidance_scale ?? 0}" /></label>
          <label>Resolution (px) <input type="number" class="form-input" data-adv="width" step="64" min="64" max="1536" value="${cfg.width ?? 512}" /></label>
        </div>
        <button type="button" class="btn-outline" data-adv-save>Save advanced settings</button>
      </details>`;
  }
  const cli = ((catalogData && catalogData.llama_cpp_cli_previews) || {})[role] || "";
  return `
    <details class="sheet-advanced">
      <summary>Advanced</summary>
      <div class="sheet-form-grid">
        <label>Runtime
          <select class="form-select" data-adv="provider">
            <option value="ollama" ${cfg.provider === "ollama" ? "selected" : ""}>Ollama (recommended)</option>
            <option value="llama_cpp" ${cfg.provider === "llama_cpp" ? "selected" : ""}>llama.cpp server</option>
          </select>
        </label>
        <label>Context window (tokens) <input type="number" class="form-input" data-adv="ctx_size" step="1024" min="512" max="131072" value="${cfg.ctx_size ?? 8192}" /></label>
        <label>KV cache precision
          <select class="form-select" data-adv="kv_cache_type">
            <option value="q8_0" ${cfg.kv_cache_type === "q8_0" ? "selected" : ""}>8-bit (recommended)</option>
            <option value="q4_0" ${cfg.kv_cache_type === "q4_0" ? "selected" : ""}>4-bit (smallest)</option>
            <option value="f16" ${cfg.kv_cache_type === "f16" ? "selected" : ""}>16-bit (full)</option>
          </select>
        </label>
        <label>MoE layers kept in CPU RAM <input type="number" class="form-input" data-adv="n_cpu_moe" min="0" max="999" value="${cfg.n_cpu_moe ?? 0}" /></label>
        <label class="span-2">.gguf file (llama.cpp only)
          <input type="text" class="form-input" data-adv="gguf_path" value="${escapeHtml(cfg.gguf_path || "")}" placeholder="/Users/you/models/model.gguf" spellcheck="false" />
        </label>
      </div>
      ${cli ? `<div class="sheet-cli"><span>Equivalent llama.cpp command</span><code>${escapeHtml(cli)}</code></div>` : ""}
      <button type="button" class="btn-outline" data-adv-save>Save advanced settings</button>
    </details>`;
}

function renderRoleSheet(role, opts = {}) {
  const sheet = document.getElementById("role-sheet");
  const body = document.getElementById("role-sheet-body");
  if (!sheet || !body || !currentSettings || !catalogData) return;
  const rm = roleMeta(role);
  const cfg = (currentSettings.models || {})[role] || {};
  const options = sheetOptions(role);
  const scroll = opts.keepScroll ? body.scrollTop : 0;
  const openAdvanced = body.querySelector(".sheet-advanced[open]") && opts.keepScroll;
  document.getElementById("role-sheet-eyebrow").textContent = `${rm.icon}  ${rm.name}`;
  document.getElementById("role-sheet-title").textContent = "Choose a model";
  const suggested = options.filter((o) => o.group === "suggested");
  const downloaded = options.filter((o) => o.group === "downloaded");
  const isText = !["diffusion", "music", "video"].includes(role);
  body.innerHTML = `
    <p class="sheet-intro">${escapeHtml(rm.job)}${role === "standby" ? " Pick something smaller than the main assistant so both fit in memory." : ""}</p>
    <div class="sheet-status" id="role-sheet-status" role="status" aria-live="polite">${escapeHtml(modelsState.sheetStatus || "")}</div>
    <div class="sheet-group-label">Suggested for this Mac</div>
    <div class="model-options">${suggested.map((o) => optionHtml(role, o, cfg)).join("")}</div>
    ${downloaded.length ? `<div class="sheet-group-label">Also downloaded</div><div class="model-options">${downloaded.map((o) => optionHtml(role, o, cfg)).join("")}</div>` : ""}
    ${
      role === "music"
        ? `<div class="sheet-group-label">Default song length</div>
           <div class="sheet-range">
             <input type="range" min="15" max="300" step="5" value="${cfg.duration_sec || 90}" data-music-duration />
             <output data-music-duration-label>${formatDuration(cfg.duration_sec || 90)}</output>
           </div>`
        : ""
    }
    ${
      role === "video"
        ? `<div class="sheet-group-label">Clip length</div>
           <div class="sheet-range">
             <input type="range" min="2" max="10" step="1" value="${cfg.duration_sec || 4}" data-video-duration />
             <output data-video-duration-label>${cfg.duration_sec || 4} s</output>
           </div>
           <p class="sheet-hint">Longer clips take proportionally longer to render.</p>
           <div class="sheet-group-label">Shape &amp; resolution</div>
           <select class="form-select" data-video-resolution>
             ${[
               ["704x448", "Landscape 704×448 (default)"],
               ["512x320", "Landscape 512×320 (fastest)"],
               ["960x544", "Landscape 960×544 (sharper, slower)"],
               ["448x704", "Portrait 448×704 (phone-shaped)"],
               ["512x512", "Square 512×512"],
             ]
               .map(([v, label]) => `<option value="${v}" ${cfg.resolution === v ? "selected" : ""}>${label}</option>`)
               .join("")}
           </select>`
        : ""
    }
    ${
      role !== "music" && role !== "video"
        ? `<form class="sheet-custom" data-custom-form>
             <label class="sheet-group-label" for="role-custom-input">${isText ? "Use a model by name" : "Use a model by Hugging Face ID"}</label>
             <div class="sheet-custom-row">
               <input type="text" id="role-custom-input" class="form-input" placeholder="${isText ? "e.g. mistral:7b" : "e.g. stabilityai/sdxl-turbo"}" spellcheck="false" autocapitalize="off" />
               <button type="submit" class="btn-outline">Use</button>
             </div>
           </form>`
        : ""
    }
    ${advancedHtml(role, cfg)}`;
  if (openAdvanced) {
    const adv = body.querySelector(".sheet-advanced");
    if (adv) adv.open = true;
  }
  body.scrollTop = scroll;
}

function openRoleSheet(role) {
  modelsState.sheetRole = role;
  modelsState.sheetStatus = "";
  renderRoleSheet(role);
  document.getElementById("role-sheet-backdrop").hidden = false;
  document.getElementById("role-sheet").hidden = false;
  document.body.classList.add("role-sheet-open");
  const close = document.getElementById("role-sheet-close");
  if (close && !document.body.classList.contains("remote-mode")) close.focus();
}

function closeRoleSheet() {
  modelsState.sheetRole = null;
  document.getElementById("role-sheet-backdrop").hidden = true;
  document.getElementById("role-sheet").hidden = true;
  document.body.classList.remove("role-sheet-open");
}

function setSheetStatus(text, kind = "") {
  modelsState.sheetStatus = text;
  const el = document.getElementById("role-sheet-status");
  if (el) {
    el.textContent = text;
    el.className = `sheet-status ${kind}`;
  }
}

// Saves one job's model settings; the server merges them into the existing configuration.
async function saveRole(role, patch, doneText) {
  if (!(sessionCtx.is_host || sessionCtx.can_access_admin)) return false;
  setSheetStatus("Saving…");
  try {
    const r = await apiFetch("/api/v1/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ models: { [role]: patch } }),
    });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    currentSettings = await r.json();
    updateTopICHeaderModels();
    modelsState.sheetStatus = doneText || "Saved.";
    renderModelsPage();
    setSheetStatus(modelsState.sheetStatus, "ok");
    appendLiveTrace("SETTINGS_SAVED", `${roleMeta(role).name}: ${currentSettings.models[role].model_id}`);
    return true;
  } catch (e) {
    setSheetStatus(`Couldn't save: ${e.message}`, "bad");
    return false;
  }
}

function useModelForRole(role, modelId, backend) {
  const patch = { model_id: modelId };
  if (role === "diffusion" && (backend === "diffusion_mps" || backend === "builtin_synth")) patch.provider = backend;
  else if (backend === "ollama") patch.provider = "ollama";
  const name = (findCatalogEntry(modelId, role) || {}).name || modelId;
  return saveRole(role, patch, `${roleMeta(role).name} now uses ${name}.`);
}

function readAdvanced(role) {
  const body = document.getElementById("role-sheet-body");
  const val = (k) => {
    const el = body.querySelector(`[data-adv="${k}"]`);
    return el ? el.value : undefined;
  };
  if (role === "diffusion") {
    const w = parseInt(val("width") || "512", 10);
    return { provider: val("provider"), steps: parseInt(val("steps") || "4", 10), guidance_scale: parseFloat(val("guidance_scale") || "0"), width: w, height: w };
  }
  return {
    provider: val("provider"),
    ctx_size: parseInt(val("ctx_size") || "8192", 10),
    kv_cache_type: val("kv_cache_type"),
    n_cpu_moe: parseInt(val("n_cpu_moe") || "0", 10),
    gguf_path: (val("gguf_path") || "").trim(),
  };
}

/* ---------- Downloads ---------- */
function setPullProgress(label, pct, kind = "") {
  const box = document.getElementById("pull-progress-box");
  if (!box) return;
  box.hidden = false;
  box.className = `pull-progress ${kind}`;
  document.getElementById("pull-progress-label").textContent = label;
  document.getElementById("pull-progress-pct").textContent = typeof pct === "number" ? `${pct}%` : "";
  document.getElementById("pull-progress-fill").style.width = `${typeof pct === "number" ? pct : kind === "ok" ? 100 : 0}%`;
}

// Streams an Ollama download. Resolves true when it finished without an error.
// Reads a download-progress stream (server state objects) until the download finishes.
// Returns "" on success or the error text.
async function followDownloadStream(response) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffered = "";
  let lastRender = 0;
  let final = null;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffered += decoder.decode(value, { stream: true });
    const lines = buffered.split("\n");
    buffered = lines.pop();
    for (const line of lines) {
      if (!line.startsWith("data: ")) continue;
      let st;
      try {
        st = JSON.parse(line.slice(6).trim());
      } catch (e) {
        continue;
      }
      if (!st.model_id) continue;
      modelsState.pulling = { kind: st.kind, id: st.model_id, pct: st.total ? Math.round((st.completed / st.total) * 100) : modelsState.pulling ? modelsState.pulling.pct : 0 };
      if (st.done) final = st;
      else setPullProgress(`Downloading ${st.model_id}: ${st.status || "downloading"}`, modelsState.pulling.pct);
      if (Date.now() - lastRender > 800) {
        lastRender = Date.now();
        renderModelsPage();
      }
    }
  }
  // The stream can also end because the connection dropped; the download keeps going on the server.
  if (!final) return null;
  return final.error || "";
}

async function finishDownload(modelId, result) {
  modelsState.pulling = null;
  if (result === null) setPullProgress(`Lost the connection while watching ${modelId}. It's still downloading on the Mac; reopen this page to see it.`, undefined, "warn");
  else if (result) setPullProgress(`Download of ${modelId} failed: ${result}`, undefined, "bad");
  else setPullProgress(`${modelId} downloaded.`, 100, "ok");
  await refreshModelsData();
  return result === "";
}

// Starts a download of any kind (chat, image, music) on the server and follows its progress.
// The download runs on the Mac, so closing this page doesn't stop it. Resolves true on success.
async function downloadModel(kind, modelId) {
  if (modelsState.pulling) {
    setPullProgress(`Already downloading ${modelsState.pulling.id}. Wait for it to finish.`, modelsState.pulling.pct, "warn");
    return false;
  }
  modelsState.pulling = { kind, id: modelId, pct: 0 };
  setPullProgress(`Starting download of ${modelId}…`, 0);
  renderModelsPage();
  let result;
  try {
    const response = await apiFetch("/api/v1/models/download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind, model_id: modelId }),
    });
    if (!response.ok || !response.body) {
      const body = await response.json().catch(() => ({}));
      throw new Error(typeof body.detail === "string" ? body.detail : `HTTP ${response.status}`);
    }
    result = await followDownloadStream(response);
  } catch (err) {
    result = err.message;
  }
  return finishDownload(modelId, result);
}

// Re-reads models, storage and job settings and redraws the Models page only if something changed,
// so downloads, removals, setting changes (from any device) and even `ollama pull` in a terminal
// show up without reloading. Runs on tab open, app resume, server notices and every 10 s while visible.
let modelsDataSignature = "";
let modelsRefreshing = false;
async function refreshModelsData() {
  if (!(sessionCtx.is_host || sessionCtx.can_access_admin) || modelsRefreshing) return;
  modelsRefreshing = true;
  try {
    const [setRes, catRes, stRes, musRes] = await Promise.all([
      apiFetch("/api/v1/settings"),
      apiFetch("/api/v1/catalog"),
      apiFetch("/api/v1/models/storage"),
      apiFetch("/api/v1/music"),
    ]);
    if (!setRes.ok || !catRes.ok) return;
    const settings = await setRes.json();
    const catalog = await catRes.json();
    const storage = stRes.ok ? await stRes.json() : modelsState.storage;
    const music = musRes.ok ? { installed: Boolean((await musRes.json()).installed) } : modelsState.music;
    const sig = JSON.stringify([
      settings.models,
      (catalog.installed_ollama_models || []).map((m) => [m.name, m.size, m.digest]),
      storage,
      music,
    ]);
    if (sig === modelsDataSignature) return;
    modelsDataSignature = sig;
    currentSettings = { ...(currentSettings || {}), models: settings.models };
    catalogData = catalog;
    modelsState.storage = storage;
    modelsState.music = music;
    updateTopICHeaderModels();
    renderModelsPage();
  } catch (e) {
  } finally {
    modelsRefreshing = false;
  }
  if (!modelsState.pulling) resumeDownloadIfRunning();
}

function isModelsTabVisible() {
  const tab = document.getElementById("tab-models");
  return Boolean(tab && tab.classList.contains("active-tab") && !document.hidden);
}

setInterval(() => {
  if (isModelsTabVisible()) refreshModelsData();
}, 10000);
document.addEventListener("visibilitychange", () => {
  if (isModelsTabVisible()) refreshModelsData();
});

// After a reload (or on another device), pick up a download that's still running on the Mac.
async function resumeDownloadIfRunning() {
  if (modelsState.pulling || !(sessionCtx.is_host || sessionCtx.can_access_admin)) return;
  try {
    const st = await (await apiFetch("/api/v1/models/download/status")).json();
    if (!st || !st.model_id || st.done) return;
    modelsState.pulling = { kind: st.kind, id: st.model_id, pct: st.total ? Math.round((st.completed / st.total) * 100) : 0 };
    setPullProgress(`Downloading ${st.model_id}…`, modelsState.pulling.pct);
    renderModelsPage();
    const response = await apiFetch("/api/v1/models/download/watch");
    await finishDownload(st.model_id, response.ok ? await followDownloadStream(response) : null);
  } catch (e) {}
}
window.pullOllamaModel = (modelId) => downloadModel("ollama", modelId);

// Two taps: the first arms the button for 4 seconds, the second deletes the files.
async function removeModel(kind, modelId) {
  const key = `${kind}:${modelId}`;
  if (modelsState.removeArmed !== key) {
    modelsState.removeArmed = key;
    renderModelsPage();
    setTimeout(() => {
      if (modelsState.removeArmed === key) {
        modelsState.removeArmed = null;
        renderModelsPage();
      }
    }, 4000);
    return;
  }
  modelsState.removeArmed = null;
  setPullProgress(`Removing ${modelId}…`, undefined);
  try {
    const r = await apiFetch("/api/v1/models/remove", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind, model_id: modelId }),
    });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof body.detail === "string" ? body.detail : `HTTP ${r.status}`);
    const freed = body.freed_bytes ? ` Freed ${formatGb(body.freed_bytes / 1024 ** 3)}.` : "";
    setPullProgress(`Removed ${modelId}.${freed}`, 100, "ok");
    if (modelsState.sheetRole) setSheetStatus(`Removed ${modelId}.${freed}`, "ok");
  } catch (e) {
    setPullProgress(`Couldn't remove ${modelId}: ${e.message}`, undefined, "bad");
    if (modelsState.sheetRole) setSheetStatus(`Couldn't remove ${modelId}: ${e.message}`, "bad");
  }
  await refreshModelsData();
}

/* ---------- Health check ---------- */
function renderHealthList() {
  const container = document.getElementById("sanity-results-container");
  const badge = document.getElementById("models-health-badge");
  if (!container) return;
  const rows = TESTABLE_ROLES.filter((r) => modelsState.health[r] || modelsState.testing.has(r));
  if (badge) {
    const failed = rows.filter((r) => modelsState.health[r] && !modelsState.health[r].ok).length;
    badge.textContent = modelsState.testing.size ? "TESTING…" : !rows.length ? "NOT RUN YET" : failed ? `${failed} FAILED` : "ALL PASSED";
    badge.classList.toggle("badge-ok", Boolean(rows.length && !failed && !modelsState.testing.size));
  }
  if (!rows.length) {
    container.innerHTML = `<div class="installed-empty">No tests yet. Use "Test all models", or Test on a single job.</div>`;
    return;
  }
  container.innerHTML = rows
    .map((role) => {
      const rm = roleMeta(role);
      if (modelsState.testing.has(role)) {
        return `<div class="health-row"><span class="health-dot testing"></span><div class="health-main"><div class="health-name">${escapeHtml(rm.name)}</div><div class="health-meta">Testing…</div></div></div>`;
      }
      const h = modelsState.health[role];
      const d = modelsState.healthDetail[role] || {};
      const when = h.at ? formatGalleryDate(h.at) : "";
      return `
        <div class="health-row ${h.ok ? "" : "is-failed"}">
          <span class="health-dot ${h.ok ? "ok" : "bad"}"></span>
          <div class="health-main">
            <div class="health-name">${escapeHtml(rm.name)} <span class="health-model">${escapeHtml(h.model_id)}</span></div>
            <div class="health-meta">${h.ok ? `Working${h.latency_ms ? ` · loaded in ${h.latency_ms} ms` : ""}` : "Failed to load"}${when ? ` · ${escapeHtml(when)}` : ""}</div>
            ${
              !h.ok
                ? `<details class="health-detail">
                     <summary>Why, and how to fix it</summary>
                     ${d.raw_error ? `<pre class="health-error">${escapeHtml(d.raw_error)}</pre>` : ""}
                     ${d.ai_explanation ? `<div class="health-explain">${formatMarkdownLite(d.ai_explanation)}</div>` : ""}
                     ${h.provider === "ollama" ? `<button type="button" class="btn-crimson" data-pull-fix="${escapeHtml(h.model_id)}">Download ${escapeHtml(h.model_id)}</button>` : ""}
                   </details>`
                : ""
            }
          </div>
        </div>`;
    })
    .join("");
}

window.runSanityCheck = async function (slots = null) {
  if (!(sessionCtx.is_host || sessionCtx.can_access_admin)) return;
  const targets = slots || TESTABLE_ROLES;
  targets.forEach((s) => modelsState.testing.add(s));
  renderModelsPage();
  try {
    const r = await apiFetch("/api/v1/sanity-check", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ slots: targets }),
    });
    renderSanityReport(r.ok ? await r.json() : null);
  } finally {
    targets.forEach((s) => modelsState.testing.delete(s));
    renderModelsPage();
    await loadSanityLogs();
  }
};

function renderSanityReport(report) {
  (report && report.results ? report.results : []).forEach((res) => {
    modelsState.health[res.slot] = { ok: Boolean(res.ok), model_id: res.model_id, provider: res.provider, latency_ms: res.latency_ms, at: Date.now() / 1000 };
    modelsState.healthDetail[res.slot] = { raw_error: res.raw_error || "", ai_explanation: res.ai_explanation || "" };
  });
}

function initModelsPage() {
  const tab = document.getElementById("tab-models");
  if (!tab) return;
  const onClick = async (e) => {
    const t = e.target.closest("button");
    if (!t) return;
    if (t.dataset.changeRole) openRoleSheet(t.dataset.changeRole);
    else if (t.dataset.testRole) runSanityCheck([t.dataset.testRole]);
    else if (t.dataset.downloadRole) {
      const role = t.dataset.downloadRole;
      const id = ((currentSettings.models || {})[role] || {}).model_id;
      if (id) downloadModel(roleKind(role), id);
    } else if (t.dataset.downloadKind) downloadModel(t.dataset.downloadKind, t.dataset.downloadId);
    else if (t.dataset.removeKind) removeModel(t.dataset.removeKind, t.dataset.removeId);
    else if (t.dataset.pullFix) downloadModel("ollama", t.dataset.pullFix);
    else if (t.dataset.optionAct) {
      const role = modelsState.sheetRole;
      const kind = roleKind(role);
      const id = t.dataset.optionId;
      const act = t.dataset.optionAct;
      if (act === "use") useModelForRole(role, id, t.dataset.optionBackend);
      else if (act === "remove") removeModel(kind, id);
      else if (act === "download") {
        setSheetStatus(`Downloading ${id}. You can close this; it keeps going.`);
        if (await downloadModel(kind, id)) setSheetStatus(`${id} downloaded.`, "ok");
        else setSheetStatus(`Download of ${id} failed. See Storage below.`, "bad");
      } else if (act === "download-use") {
        setSheetStatus(`Downloading ${id}. You can close this; it keeps going.`);
        if (await downloadModel(kind, id)) await useModelForRole(role, id, t.dataset.optionBackend || kind);
        else setSheetStatus(`Download of ${id} failed. See Storage below.`, "bad");
      }
    } else if (t.hasAttribute("data-adv-save")) {
      saveRole(modelsState.sheetRole, readAdvanced(modelsState.sheetRole), "Advanced settings saved.");
    }
  };
  const onSubmit = (e) => {
    const form = e.target;
    if (form.id === "pull-model-form") {
      e.preventDefault();
      const input = document.getElementById("pull-model-input");
      const val = input.value.trim();
      if (val) pullOllamaModel(val).then((ok) => { if (ok) input.value = ""; });
    } else if (form.hasAttribute("data-custom-form")) {
      e.preventDefault();
      const val = form.querySelector("input").value.trim();
      const role = modelsState.sheetRole;
      if (!val || !role) return;
      useModelForRole(role, val, role === "diffusion" ? "diffusion_mps" : "ollama");
    }
  };
  const onInput = (e) => {
    if (e.target.matches("[data-video-duration]")) {
      const label = document.querySelector("[data-video-duration-label]");
      if (label) label.textContent = `${e.target.value} s`;
    }
    if (e.target.matches("[data-music-duration]")) {
      const label = document.querySelector("[data-music-duration-label]");
      if (label) label.textContent = formatDuration(parseInt(e.target.value, 10));
    }
  };
  const onChange = (e) => {
    if (e.target.matches("[data-video-duration]")) {
      const sec = parseInt(e.target.value, 10);
      saveRole("video", { duration_sec: sec }, `Videos default to ${sec} seconds.`);
    }
    if (e.target.matches("[data-video-resolution]")) {
      saveRole("video", { resolution: e.target.value }, `Videos render at ${e.target.value.replace("x", "×")}.`);
    }
    if (e.target.matches("[data-music-duration]")) {
      const sec = parseInt(e.target.value, 10);
      saveRole("music", { duration_sec: sec }, `Songs default to ${formatDuration(sec)}.`);
    }
  };

  // The sheet lives on <body>, not inside the tab: iOS positions "fixed" elements relative to a
  // scrolling/animated ancestor, which pushed the sheet's close button out of reach on iPhones.
  const sheet = document.getElementById("role-sheet");
  const backdrop = document.getElementById("role-sheet-backdrop");
  document.body.appendChild(backdrop);
  document.body.appendChild(sheet);
  [tab, sheet].forEach((el) => {
    el.addEventListener("click", onClick);
    el.addEventListener("submit", onSubmit);
    el.addEventListener("input", onInput);
    el.addEventListener("change", onChange);
  });
  document.getElementById("role-sheet-close").addEventListener("click", closeRoleSheet);
  document.getElementById("role-sheet-done").addEventListener("click", closeRoleSheet);
  backdrop.addEventListener("click", closeRoleSheet);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && modelsState.sheetRole) closeRoleSheet();
  });

  // Swipe the sheet's header down to dismiss it (phones)
  const head = sheet.querySelector(".role-sheet-head");
  let dragY = null;
  head.addEventListener("touchstart", (e) => { dragY = e.touches[0].clientY; sheet.style.transition = "none"; }, { passive: true });
  head.addEventListener("touchmove", (e) => {
    if (dragY === null) return;
    sheet.style.setProperty("--sheet-drag", `${Math.max(0, e.touches[0].clientY - dragY)}px`);
  }, { passive: true });
  head.addEventListener("touchend", (e) => {
    if (dragY === null) return;
    const dy = e.changedTouches[0].clientY - dragY;
    dragY = null;
    sheet.style.transition = "";
    sheet.style.removeProperty("--sheet-drag");
    if (dy > 80) closeRoleSheet();
  });
}

async function loadSanityLogs() {
  if (!(sessionCtx.is_host || sessionCtx.can_access_admin)) return;
  const r = await apiFetch("/api/v1/sanity-logs");
  if (!r.ok) return;
  const logs = await r.json();
  // Seed the Models page health list from the newest logged result per job (logs are newest first)
  let seeded = false;
  logs.forEach((l) => {
    if (!modelsState.health[l.slot] && TESTABLE_ROLES.includes(l.slot)) {
      modelsState.health[l.slot] = { ok: l.status === "PASS", model_id: l.model_id, provider: "", latency_ms: 0, at: l.created_at };
      modelsState.healthDetail[l.slot] = { raw_error: l.raw_error || "", ai_explanation: l.ai_explanation || "" };
      seeded = true;
    }
  });
  if (seeded) renderModelsPage();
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
      <div style="padding:5px 0; border-bottom:1px dashed var(--border-card);">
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
    promptInput.placeholder = `Command PixelBro as ${preferredName} (e.g., 'Write a Swift iOS networking class' or 'Create an image of...')`;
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
      // Someone else's profile seen from a non-host device: the server sends only the shareable part
      if (p.limited) {
        return `
        <div class="panel-box profile-card-limited" style="background:var(--bg-deep); margin-bottom:0;">
          <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
            <span style="display:inline-block; width:10px; height:10px; border-radius:50%; background:${escapeHtml(p.avatar_color || "#4a8dff")};"></span>
            <strong style="font-size:14px; color:var(--text-primary);">${escapeHtml(p.display_name)}</strong>
            ${p.honorific ? `<span class="chip-badge" style="color:var(--amber-pin); border-color:var(--amber-pin);">Addresses As: "${escapeHtml(p.honorific)}"</span>` : ""}
          </div>
          ${p.role_relation ? `<div style="font-size:12px; color:var(--text-secondary); margin-top:6px;">Role: <b>${escapeHtml(p.role_relation)}</b></div>` : ""}
          <div style="margin-top:10px; padding:10px 14px; border-radius:var(--radius-md); background:var(--surface-1); font-size:13px; line-height:1.55; color:var(--text-primary);">
            ${p.public_summary ? escapeHtml(p.public_summary) : `<span style="color:var(--text-muted);">No summary yet.</span>`}
          </div>
          <div style="margin-top:8px; font-size:11.5px; color:var(--text-muted);">🔒 Full dossier visible only to ${escapeHtml(p.display_name)} and the host.</div>
        </div>`;
      }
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
                  `<span style="display:inline-block; background:rgba(var(--danger-rgb),0.08); border:1px solid rgba(var(--danger-rgb),0.25); border-radius:var(--radius-pill); padding:3px 10px; font-size:11px; color:var(--text-primary); margin:2px 4px 2px 0;">• ${escapeHtml(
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
                title="Have PixelBro scan all past messages from this user and update their behavioral dossier"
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
                  ? `<button type="button" class="btn-outline" style="padding:4px 10px; font-size:10px; color:var(--danger-text); border-radius:var(--radius-pill);" onclick="deleteUserProfileById('${escapeHtml(
                      p.profile_id
                    )}')">✕</button>`
                  : ""
              }`
        : `<span class="chip-badge" style="color:var(--text-muted); border-color:var(--border-card); border-radius:var(--radius-pill);">🔒 VIEW ONLY (LOCKED)</span>`;

      return `
        <div class="panel-box" style="border-color:${isActiveDeviceProf ? "var(--amber-pin)" : "var(--red-dim)"}; background:var(--bg-deep); margin-bottom:0;">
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

          <div style="background:var(--bg-deep); border-left:3px solid var(--red-core); padding:10px 14px; border-radius:var(--radius-md); font-size:12px; color:var(--text-primary); line-height:1.55; margin-bottom:10px; box-shadow:var(--shiny-specular);">
            <div style="font-family:var(--font-mono); font-size:9.5px; color:var(--red-bright); font-weight:700; margin-bottom:3px; letter-spacing:0.5px;">
              🧠 PixelBro BEHAVIORAL DOSSIER:
            </div>
            ${escapeHtml(p.bio_summary)}
          </div>

          <div style="display:grid; grid-template-columns:1fr; gap:8px; font-size:11px; margin-bottom:10px;">
            <div style="background:var(--surface-1); padding:8px 12px; border-radius:var(--radius-md); border:1px solid var(--bg-deep); box-shadow:var(--shiny-specular);">
              <strong style="color:var(--amber-pin); font-family:var(--font-mono); font-size:10px;">🎭 DETECTED HUMOR &amp; VIBE:</strong>
              <span style="color:var(--text-secondary);"> ${escapeHtml(p.humor_and_tone)}</span>
            </div>
            <div style="background:var(--surface-1); padding:8px 12px; border-radius:var(--radius-md); border:1px solid var(--bg-deep); box-shadow:var(--shiny-specular);">
              <strong style="color:var(--emerald-ok); font-family:var(--font-mono); font-size:10px;">🎯 PixelBro RESPONSE STRATEGY:</strong>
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
    saveBtn.textContent = "Saving…";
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
          errMsg = typeof errJson.detail === "string" ? errJson.detail : formatValidationErrors(errJson.detail);
        }
      } catch (_) {}
      if (errorBox) {
        errorBox.textContent = errMsg;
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
// Many triggers (each rendered message with task/memory actions, sync signals) collapse into one reload.
let taskMemoryRefreshTimer = null;
function scheduleTaskMemoryRefresh() {
  clearTimeout(taskMemoryRefreshTimer);
  taskMemoryRefreshTimer = setTimeout(() => {
    loadTasks();
    loadMemories();
  }, 400);
}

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
  const r = await apiFetch(`/api/v1/tasks/${id}`, { method: "DELETE" });
  if (r.status === 403) alert("Only the host or whoever added this task can delete it.");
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
  const r = await apiFetch(`/api/v1/memories/${id}`, { method: "DELETE" });
  if (r.status === 403) alert("Only the host or whoever added this memory can delete it.");
};

async function onGenerateBriefing() {
  const box = document.getElementById("briefing-content");
  box.textContent = "Synthesizing executive briefing from your tasks, memories, and M1 Pro telemetry...";
  const r = await apiFetch("/api/v1/briefing");
  const data = await r.json();
  box.innerHTML = formatMarkdownLite(data.briefing || "");
}

/* ==================== DEVICE KEY (remote devices over HTTPS) ==================== */
// The login is tied to an ECDSA key created with extractable=false and kept in IndexedDB, so it can't be
// copied off the device. Key-bound sessions last 20 minutes and are renewed here by signing a challenge.
const DEVICE_KEY_REFRESH_MS = 8 * 60 * 1000;
let deviceKeyLastRefresh = Date.now();

function deviceKeysSupported() {
  return Boolean(window.isSecureContext && window.crypto && crypto.subtle && window.indexedDB);
}

function deviceKeyStore(mode, fn) {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open("pixelbro-device", 1);
    open.onupgradeneeded = () => open.result.createObjectStore("keys");
    open.onerror = () => reject(open.error);
    open.onsuccess = () => {
      const tx = open.result.transaction("keys", mode);
      const req = fn(tx.objectStore("keys"));
      tx.oncomplete = () => resolve(req && req.result);
      tx.onerror = () => reject(tx.error);
    };
  });
}

const bufToB64 = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf)));

async function signedDeviceLogin(rec) {
  const c = await apiFetch("/api/v1/auth/challenge", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ device_id: rec.device_id }),
  }).then((r) => r.json());
  const sig = await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, rec.privateKey, new TextEncoder().encode(c.nonce));
  const r = await apiFetch("/api/v1/auth/key-login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ device_id: rec.device_id, nonce: c.nonce, signature: bufToB64(sig) }),
  });
  if (r.ok) deviceKeyLastRefresh = Date.now();
  return r.ok;
}

async function initDeviceKey() {
  if (sessionCtx.is_host || !sessionCtx.authenticated || !deviceKeysSupported()) return;
  try {
    let rec = await deviceKeyStore("readonly", (st) => st.get("device"));
    if (!sessionCtx.key_bound) {
      // First HTTPS visit of a device paired before device keys existed: create and register its key.
      const kp = await crypto.subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, false, ["sign", "verify"]);
      const spki = await crypto.subtle.exportKey("spki", kp.publicKey);
      const r = await apiFetch("/api/v1/auth/bind-key", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ public_key: bufToB64(spki) }),
      });
      if (!r.ok) return;
      rec = { device_id: sessionCtx.device_id, privateKey: kp.privateKey, publicKey: kp.publicKey };
      await deviceKeyStore("readwrite", (st) => st.put(rec, "device"));
      sessionCtx.key_bound = true;
      deviceKeyLastRefresh = Date.now();
    }
    if (!rec || rec.device_id !== sessionCtx.device_id) return;
    const refresh = () => signedDeviceLogin(rec).catch(() => {});
    setInterval(refresh, DEVICE_KEY_REFRESH_MS);
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible" && Date.now() - deviceKeyLastRefresh > 4 * 60 * 1000) refresh();
    });
  } catch (_) {}
}

/* ==================== SECURITY ALERTS (Host) ==================== */
function showSecurityAlert(data) {
  const toast = document.createElement("div");
  toast.className = "security-toast";
  toast.setAttribute("role", "alert");
  toast.innerHTML = `
    <div class="security-toast-title">Security alert</div>
    <div class="security-toast-body">${escapeHtml(data.message || "Suspicious access was blocked.")}</div>
    <button type="button" class="btn-outline">Dismiss</button>`;
  toast.querySelector("button").addEventListener("click", () => toast.remove());
  document.body.appendChild(toast);
  if (typeof loadHostVerificationCodeAndDevices === "function") loadHostVerificationCodeAndDevices();
}

/* ==================== APPEARANCE: AUTO / LIGHT / DARK ==================== */
// Saved per device in localStorage; the inline <head> script applies it before first paint.
const THEME_COLORS = { dark: "#0e1124", light: "#e4e1d8" };
const prefersLightQuery = window.matchMedia ? window.matchMedia("(prefers-color-scheme: light)") : null;

function getThemePreference() {
  try {
    return localStorage.getItem("pixelbro_theme") || "dark";
  } catch (_) {
    return "dark";
  }
}

function applyThemePreference(pref) {
  const resolved = pref === "light" || (pref === "auto" && prefersLightQuery && prefersLightQuery.matches) ? "light" : "dark";
  const root = document.documentElement;
  root.setAttribute("data-theme", resolved);
  root.setAttribute("data-theme-pref", pref);
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", THEME_COLORS[resolved]);
  document.querySelectorAll(".theme-option").forEach((b) => {
    const on = b.dataset.themeChoice === pref;
    b.classList.toggle("is-selected", on);
    b.setAttribute("aria-checked", on ? "true" : "false");
  });
  const btn = document.getElementById("btn-theme-toggle");
  if (btn) btn.title = `Appearance: ${pref.charAt(0).toUpperCase() + pref.slice(1)}`;
}

function initThemeSwitcher() {
  applyThemePreference(getThemePreference());
  if (prefersLightQuery) {
    const onSystemChange = () => {
      if (getThemePreference() === "auto") applyThemePreference("auto");
    };
    if (prefersLightQuery.addEventListener) prefersLightQuery.addEventListener("change", onSystemChange);
    else if (prefersLightQuery.addListener) prefersLightQuery.addListener(onSystemChange);
  }

  const btn = document.getElementById("btn-theme-toggle");
  const menu = document.getElementById("theme-menu");
  if (!btn || !menu) return;
  const close = () => {
    menu.hidden = true;
    btn.setAttribute("aria-expanded", "false");
  };
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    menu.hidden = !menu.hidden;
    btn.setAttribute("aria-expanded", menu.hidden ? "false" : "true");
  });
  menu.addEventListener("click", (e) => {
    const opt = e.target.closest("[data-theme-choice]");
    if (!opt) return;
    try {
      localStorage.setItem("pixelbro_theme", opt.dataset.themeChoice);
    } catch (_) {}
    applyThemePreference(opt.dataset.themeChoice);
    close();
  });
  document.addEventListener("click", (e) => {
    if (!menu.hidden && !menu.contains(e.target) && !btn.contains(e.target)) close();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !menu.hidden) close();
  });
}

/* ==================== MESSAGE MENU: RATE / EDIT / COPY ==================== */
// Right-click (desktop) or long-press (touch) on a message opens this menu.
const msgMenuState = { card: null, openedByTouchAt: 0 };

function ratingBadgeHtml(rating) {
  if (rating > 0) return `<span class="rating-chip is-up" title="You rated this a good response">👍</span>`;
  if (rating < 0) return `<span class="rating-chip is-down" title="You rated this a bad response">👎</span>`;
  return "";
}

function activeChatIsEphemeral() {
  const t = chatThreadsList.find((c) => c.chat_id === activeChatId);
  return Boolean(t && t.is_ephemeral);
}

function isEditableCard(card) {
  if (!card || card.dataset.role !== "user" || card.dataset.mine !== "1" || !card.dataset.messageId) return false;
  const userCards = document.querySelectorAll("#chat-stream .msg-card.user-msg[data-message-id]");
  return userCards.length > 0 && userCards[userCards.length - 1] === card;
}

function isEditableTarget(el) {
  return Boolean(
    el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.isContentEditable)
  );
}

// Drops any native text selection (and with it the iOS Copy / Translate bar) unless the user is typing.
function clearNativeSelection() {
  if (isEditableTarget(document.activeElement)) return;
  try {
    const sel = window.getSelection();
    if (sel && sel.rangeCount) sel.removeAllRanges();
  } catch (_) {}
}

function openMessageMenu(card, x, y) {
  const menu = document.getElementById("msg-context-menu");
  if (!menu || !card || !card.dataset.messageId) return;
  clearNativeSelection();
  msgMenuState.card = card;
  document.querySelectorAll(".msg-card.menu-target").forEach((c) => c.classList.remove("menu-target"));
  card.classList.add("menu-target");

  const isAssistant = card.dataset.role === "assistant";
  const ephemeral = activeChatIsEphemeral();
  const rating = Number(card.dataset.rating || 0);
  menu.querySelector(".msg-menu-rate").hidden = !isAssistant;
  menu.querySelectorAll("[data-action='rate-up'], [data-action='rate-down']").forEach((b) => {
    b.disabled = ephemeral;
    b.classList.toggle("is-selected", (b.dataset.action === "rate-up" && rating > 0) || (b.dataset.action === "rate-down" && rating < 0));
  });
  menu.querySelector(".msg-menu-note").hidden = !(isAssistant && ephemeral);
  menu.querySelector("[data-action='clear-rating']").hidden = !(isAssistant && rating && !ephemeral);
  menu.querySelector("[data-action='edit']").hidden = !isEditableCard(card);
  menu.querySelector(".msg-menu-comment").hidden = true;
  menu.querySelector(".msg-menu-main").hidden = false;

  menu.hidden = false;
  const backdrop = document.getElementById("msg-menu-backdrop");
  if (document.body.classList.contains("remote-mode")) {
    // Bottom sheet on touch layouts
    menu.style.left = "";
    menu.style.top = "";
    if (backdrop) backdrop.hidden = false;
  } else {
    const rect = menu.getBoundingClientRect();
    menu.style.left = `${Math.max(8, Math.min(x, window.innerWidth - rect.width - 8))}px`;
    menu.style.top = `${Math.max(8, Math.min(y, window.innerHeight - rect.height - 8))}px`;
  }
}

function closeMessageMenu() {
  const menu = document.getElementById("msg-context-menu");
  if (menu) menu.hidden = true;
  const backdrop = document.getElementById("msg-menu-backdrop");
  if (backdrop) backdrop.hidden = true;
  document.querySelectorAll(".msg-card.menu-target").forEach((c) => c.classList.remove("menu-target"));
  msgMenuState.card = null;
}

async function submitMessageFeedback(card, rating, comment = "") {
  const r = await apiFetch(
    `/api/v1/chats/${encodeURIComponent(activeChatId)}/messages/${encodeURIComponent(card.dataset.messageId)}/feedback`,
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ rating, comment }) }
  );
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    alert(data.detail || "Could not save your rating.");
    return false;
  }
  if (rating) card.dataset.rating = String(rating);
  else delete card.dataset.rating;
  const slot = card.querySelector(".msg-rating");
  if (slot) slot.innerHTML = ratingBadgeHtml(rating);
  return true;
}

function startInlineEdit(card) {
  if (!isEditableCard(card) || card.classList.contains("is-editing")) return;
  const body = card.querySelector(".msg-body");
  if (!body) return;
  card.classList.add("is-editing");
  const original = card._rawContent || body.textContent || "";
  const editor = document.createElement("div");
  editor.className = "msg-edit-box";
  editor.innerHTML = `
    <textarea class="form-textarea msg-edit-input" rows="3" maxlength="12000"></textarea>
    <div class="msg-edit-hint">Sending replaces this message and PixelBro's reply after it.</div>
    <div class="msg-edit-actions">
      <button type="button" class="btn-outline" data-edit="cancel">Cancel</button>
      <button type="button" class="btn-crimson" data-edit="send">Send</button>
    </div>`;
  const ta = editor.querySelector("textarea");
  ta.value = original;
  body.hidden = true;
  body.after(editor);
  ta.focus();
  ta.setSelectionRange(ta.value.length, ta.value.length);

  const cancel = () => {
    editor.remove();
    body.hidden = false;
    card.classList.remove("is-editing");
  };
  editor.querySelector("[data-edit='cancel']").addEventListener("click", cancel);
  ta.addEventListener("keydown", (e) => {
    if (e.key === "Escape") cancel();
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) editor.querySelector("[data-edit='send']").click();
  });
  editor.querySelector("[data-edit='send']").addEventListener("click", async () => {
    const text = ta.value.trim();
    if (!text) return;
    if (text === original.trim()) return cancel();
    const chatId = activeChatId;
    const editedId = card.dataset.messageId;

    // Revert right away on this device: drop the old reply (and anything after it), show the edited
    // prompt as pending and a regenerating placeholder. Doesn't wait for WebSocket events.
    let next = card.nextElementSibling;
    while (next) {
      const after = next.nextElementSibling;
      if (next.dataset && next.dataset.messageId) renderedMessageIds.delete(Number(next.dataset.messageId));
      next.remove();
      next = after;
    }
    editor.remove();
    body.innerHTML = formatMarkdownLite(text);
    body.hidden = false;
    card.classList.remove("is-editing");
    card.classList.add("is-pending");
    const placeholder = document.createElement("div");
    placeholder.className = "msg-card assistant-msg streaming-card edit-regen-placeholder";
    placeholder.innerHTML = `
      <div class="msg-meta-bar"><span class="msg-badge">REGENERATING RESPONSE…</span></div>
      <div class="msg-body"><span class="typing-dots"><i></i><i></i><i></i></span></div>`;
    card.after(placeholder);
    scrollToChatBottom(true);

    try {
      const r = await apiFetch(
        `/api/v1/chats/${encodeURIComponent(chatId)}/messages/${encodeURIComponent(editedId)}/edit`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ content: text, route_override: card._routeOverride || "auto" }),
        }
      );
      const data = await r.json().catch(() => ({}));
      if (!r.ok) {
        alert(typeof data.detail === "string" ? data.detail : "Could not edit the message.");
        if (chatId === activeChatId) await loadMessages();
        return;
      }
      if (chatId !== activeChatId) return;
      // Replace the pending card with the stored exchange (ids dedupe anything WebSocket already drew).
      if (card.isConnected) {
        renderedMessageIds.delete(Number(editedId));
        card.remove();
      }
      if (data.user_message) appendMessageCard(data.user_message);
      if (data.reply) appendMessageCard(data.reply);
    } catch (err) {
      alert(`Network error: ${err.message}`);
      if (chatId === activeChatId) await loadMessages();
    }
  });
}

function handleMessagesTruncated(data) {
  if ((data.chat_id || "chat-main") !== activeChatId) return;
  const from = Number(data.from_message_id || 0);
  document.querySelectorAll("#chat-stream .msg-card[data-message-id]").forEach((card) => {
    const id = Number(card.dataset.messageId);
    if (id >= from) {
      renderedMessageIds.delete(id);
      card.remove();
    }
  });
  highestRenderedMessageId = Math.max(0, ...Array.from(renderedMessageIds));
}

function initMessageMenu() {
  const stream = document.getElementById("chat-stream");
  const menu = document.getElementById("msg-context-menu");
  if (!stream || !menu) return;

  const inEditBox = (el) => Boolean(el && el.closest && el.closest(".msg-edit-box"));

  // iOS Safari ignores user-select in some long-press paths; strip any selection it makes on touch
  // layouts or while our menu is open, so its native callout never appears over the menu.
  document.addEventListener("selectionchange", () => {
    if (!menu.hidden || document.body.classList.contains("remote-mode")) clearNativeSelection();
  });

  // Never show the browser's own context menu or start a native text selection in the chat;
  // only the inline edit box keeps normal text behavior.
  stream.addEventListener("contextmenu", (e) => {
    if (inEditBox(e.target)) return;
    e.preventDefault();
    const card = e.target.closest(".msg-card[data-message-id]");
    if (!card || card.classList.contains("is-editing")) return;
    if (Date.now() - msgMenuState.openedByTouchAt < 800) return;
    openMessageMenu(card, e.clientX, e.clientY);
  });
  stream.addEventListener("selectstart", (e) => {
    if (!inEditBox(e.target)) e.preventDefault();
  });
  stream.addEventListener("dragstart", (e) => {
    if (!inEditBox(e.target)) e.preventDefault();
  });

  // Long-press for touch screens (iOS Safari never fires contextmenu)
  let pressTimer = null;
  let startX = 0;
  let startY = 0;
  stream.addEventListener(
    "touchstart",
    (e) => {
      const card = e.target.closest(".msg-card[data-message-id]");
      if (!card || card.classList.contains("is-editing") || e.touches.length !== 1) return;
      startX = e.touches[0].clientX;
      startY = e.touches[0].clientY;
      pressTimer = setTimeout(() => {
        pressTimer = null;
        clearNativeSelection();
        msgMenuState.openedByTouchAt = Date.now();
        if (navigator.vibrate) navigator.vibrate(12);
        openMessageMenu(card, startX, startY);
      }, 480);
    },
    { passive: true }
  );
  const cancelPress = () => {
    if (pressTimer) clearTimeout(pressTimer);
    pressTimer = null;
  };
  stream.addEventListener(
    "touchmove",
    (e) => {
      if (!pressTimer) return;
      const t = e.touches[0];
      if (Math.abs(t.clientX - startX) > 10 || Math.abs(t.clientY - startY) > 10) cancelPress();
    },
    { passive: true }
  );
  stream.addEventListener("touchend", cancelPress);
  stream.addEventListener("touchcancel", cancelPress);

  document.addEventListener("click", (e) => {
    // Lifting the finger after a long-press fires a click; don't let it close the menu it just opened.
    if (Date.now() - msgMenuState.openedByTouchAt < 700) return;
    if (!menu.hidden && !menu.contains(e.target)) closeMessageMenu();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !menu.hidden) closeMessageMenu();
  });
  stream.addEventListener("scroll", () => {
    if (!menu.hidden && !document.body.classList.contains("remote-mode")) closeMessageMenu();
  });
  const backdrop = document.getElementById("msg-menu-backdrop");
  if (backdrop) backdrop.addEventListener("click", closeMessageMenu);

  menu.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-action]");
    const card = msgMenuState.card;
    if (!btn || !card) return;
    e.stopPropagation();
    const action = btn.dataset.action;
    if (action === "rate-up" || action === "rate-down") {
      const rating = action === "rate-up" ? 1 : -1;
      if (await submitMessageFeedback(card, rating)) {
        // Offer an optional note — notes weigh heavily when PixelBro distills preferences.
        menu.dataset.pendingRating = String(rating);
        menu.querySelector(".msg-menu-main").hidden = true;
        const box = menu.querySelector(".msg-menu-comment");
        box.hidden = false;
        box.querySelector(".msg-menu-comment-title").textContent =
          rating > 0 ? "Thanks! What did you like? (optional)" : "Thanks! What was wrong? (optional)";
        const ta = box.querySelector("textarea");
        ta.value = "";
        if (!document.body.classList.contains("remote-mode")) ta.focus();
      }
    } else if (action === "send-note") {
      const note = menu.querySelector(".msg-menu-comment textarea").value.trim();
      if (note) await submitMessageFeedback(card, Number(menu.dataset.pendingRating || 0), note);
      closeMessageMenu();
    } else if (action === "skip-note") {
      closeMessageMenu();
    } else if (action === "clear-rating") {
      await submitMessageFeedback(card, 0);
      closeMessageMenu();
    } else if (action === "edit") {
      closeMessageMenu();
      startInlineEdit(card);
    } else if (action === "copy") {
      const text = card._rawContent || (card.querySelector(".msg-body") || {}).innerText || "";
      try {
        await navigator.clipboard.writeText(text);
      } catch (_) {
        const ta = document.createElement("textarea");
        ta.value = text;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
      }
      closeMessageMenu();
    }
  });
}

/* ==================== LEARNED PREFERENCES PANEL (Settings) ==================== */
async function loadPreferencesPanel() {
  if (!(sessionCtx.is_host || sessionCtx.can_access_admin)) return;
  try {
    const r = await apiFetch("/api/v1/preferences");
    if (r.ok) renderPreferencesPanel(await r.json());
  } catch (e) {}
}

function renderPreferencesPanel(data) {
  const prefs = data.preferences || {};
  const stats = data.stats || {};
  const statsEl = document.getElementById("pref-stats");
  if (statsEl) {
    statsEl.innerHTML = `
      <div><span>Good</span><strong class="accent-ok">${Number(stats.up) || 0}</strong></div>
      <div><span>Bad</span><strong class="accent-red">${Number(stats.down) || 0}</strong></div>
      <div><span>Guide updated</span><strong>${prefs.updated_at ? escapeHtml(formatGalleryDate(prefs.updated_at)) : "Never"}</strong></div>`;
  }
  const ta = document.getElementById("pref-guide-input");
  if (ta && document.activeElement !== ta) ta.value = prefs.guide || "";
}

function initPreferencesPanel() {
  const status = (msg, isErr) => {
    const el = document.getElementById("pref-status");
    if (!el) return;
    el.textContent = msg;
    el.classList.toggle("is-error", Boolean(isErr));
  };
  const rebuild = document.getElementById("btn-pref-rebuild");
  if (rebuild) {
    rebuild.addEventListener("click", async () => {
      rebuild.disabled = true;
      status("PixelBro is reviewing the feedback…");
      const r = await apiFetch("/api/v1/preferences/rebuild", { method: "POST" });
      const data = await r.json().catch(() => ({}));
      rebuild.disabled = false;
      if (!r.ok) return status(data.detail || "Rebuild failed.", true);
      renderPreferencesPanel(data);
      status("Guide rebuilt from feedback.");
    });
  }
  const save = document.getElementById("btn-pref-save");
  if (save) {
    save.addEventListener("click", async () => {
      const guide = document.getElementById("pref-guide-input").value;
      const r = await apiFetch("/api/v1/preferences", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ guide }),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) return status(typeof data.detail === "string" ? data.detail : "Save failed.", true);
      renderPreferencesPanel(data);
      status(guide.trim() ? "Guide saved." : "Guide cleared.");
    });
  }
  const exp = document.getElementById("btn-pref-export");
  if (exp) {
    exp.addEventListener("click", async () => {
      const r = await apiFetch("/api/v1/preferences/export");
      if (!r.ok) return status("Export failed.", true);
      const url = URL.createObjectURL(await r.blob());
      const a = document.createElement("a");
      a.href = url;
      a.download = "pixelbro_feedback.jsonl";
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 2000);
    });
  }
}

/* ==================== HOST CHAT ARCHIVE ==================== */
// Chats deleted from remote devices are archived server-side; only the Host can see, restore, edit or purge them.
const archiveState = { chats: [], expanded: false, selectedId: null, purgeArmedUntil: 0 };

async function loadArchivedChats() {
  try {
    const r = await apiFetch("/api/v1/archive/chats");
    if (!r.ok) return;
    const data = await r.json();
    archiveState.chats = Array.isArray(data.archived) ? data.archived : [];
    renderArchiveSection();
  } catch (e) {}
}

function renderArchiveSection() {
  const countEl = document.getElementById("chat-archive-count");
  const listEl = document.getElementById("chat-archive-list");
  const section = document.getElementById("chat-archive-section");
  if (!listEl || !section) return;
  const n = archiveState.chats.length;
  if (countEl) countEl.textContent = String(n);
  section.classList.toggle("has-items", n > 0);
  section.classList.toggle("expanded", archiveState.expanded);
  listEl.hidden = !archiveState.expanded;
  listEl.innerHTML = n
    ? archiveState.chats
        .map(
          (c) => `
        <button type="button" class="chat-rail-tab archived-tab" data-archived-id="${escapeHtml(c.chat_id)}"
          title="${escapeHtml(c.title)} · ${escapeHtml(c.owner_username || "")} — deleted by ${escapeHtml(c.archived_by || "a remote device")}">
          <span class="chat-tab-icon-wrap"><span>${escapeHtml((c.icon || "💬").trim())}</span></span>
          <span class="chat-tab-text">
            <span class="chat-tab-full-name">${escapeHtml(c.title)}</span>
            <span class="chat-tab-owner">${escapeHtml(c.owner_username || "User")} · ${escapeHtml(formatGalleryDate(c.archived_at))}</span>
          </span>
        </button>`
        )
        .join("")
    : `<div class="chat-archive-empty">No archived chats.</div>`;
  if (archiveState.selectedId) {
    if (!archiveState.chats.some((c) => c.chat_id === archiveState.selectedId)) closeArchiveModal();
  }
}

async function openArchiveModal(chatId) {
  const chat = archiveState.chats.find((c) => c.chat_id === chatId);
  if (!chat) return;
  archiveState.selectedId = chatId;
  archiveState.purgeArmedUntil = 0;
  document.getElementById("archive-title-input").value = chat.title || "";
  document.getElementById("archive-icon-input").value = (chat.icon || "💬").trim();
  document.getElementById("archive-error").style.display = "none";
  document.getElementById("archive-chat-info").innerHTML = `
    <div><span>Created by</span><strong>${escapeHtml(chat.owner_username || "User")}</strong></div>
    <div><span>Deleted by</span><strong>${escapeHtml(chat.archived_by || "Remote device")}</strong></div>
    <div><span>Deleted</span><strong>${escapeHtml(formatGalleryDate(chat.archived_at))}</strong></div>
    <div><span>Messages</span><strong>${Number(chat.message_count) || 0}${chat.is_locked ? " · Locked chat" : ""}</strong></div>`;
  renderArchivePurgeButton();
  const preview = document.getElementById("archive-chat-preview");
  preview.innerHTML = `<div class="archive-preview-empty">Loading messages…</div>`;
  document.getElementById("archive-chat-modal").classList.add("open");
  try {
    const r = await apiFetch(`/api/v1/archive/chats/${encodeURIComponent(chatId)}/messages?limit=30`);
    const data = await r.json();
    const msgs = Array.isArray(data.messages) ? data.messages : [];
    preview.innerHTML = msgs.length
      ? msgs
          .map((m) => {
            const meta = m.metadata || {};
            const who = m.role === "user" ? meta.profile_name || meta.source_device || "User" : "PixelBro";
            const text = meta.image_url ? "[Image]" : (m.content || "").slice(0, 400);
            return `<div class="archive-msg ${m.role === "user" ? "is-user" : ""}"><span>${escapeHtml(who)}</span>${escapeHtml(text)}</div>`;
          })
          .join("")
      : `<div class="archive-preview-empty">This chat has no messages.</div>`;
    preview.scrollTop = preview.scrollHeight;
  } catch (e) {
    preview.innerHTML = `<div class="archive-preview-empty">Could not load messages.</div>`;
  }
}

function closeArchiveModal() {
  archiveState.selectedId = null;
  const m = document.getElementById("archive-chat-modal");
  if (m) m.classList.remove("open");
}

function renderArchivePurgeButton() {
  const btn = document.getElementById("btn-archive-purge");
  if (btn) btn.textContent = Date.now() < archiveState.purgeArmedUntil ? "Tap again to purge forever" : "Purge";
}

function showArchiveError(msg) {
  const el = document.getElementById("archive-error");
  el.textContent = msg;
  el.style.display = "block";
}

async function archiveAction(method, suffix, body) {
  const id = archiveState.selectedId;
  if (!id) return null;
  const r = await apiFetch(`/api/v1/archive/chats/${encodeURIComponent(id)}${suffix}`, {
    method,
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    showArchiveError(typeof data.detail === "string" ? data.detail : formatValidationErrors(data.detail));
    return null;
  }
  if (Array.isArray(data.archived)) {
    archiveState.chats = data.archived;
    renderArchiveSection();
  }
  return data;
}

function initArchiveControls() {
  const toggle = document.getElementById("btn-toggle-archive");
  if (toggle) {
    toggle.addEventListener("click", () => {
      archiveState.expanded = !archiveState.expanded;
      renderArchiveSection();
    });
  }
  const list = document.getElementById("chat-archive-list");
  if (list) {
    list.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-archived-id]");
      if (btn) openArchiveModal(btn.dataset.archivedId);
    });
  }
  const modal = document.getElementById("archive-chat-modal");
  if (modal) modal.addEventListener("click", (e) => { if (e.target === modal) closeArchiveModal(); });
  document.getElementById("btn-archive-close").addEventListener("click", closeArchiveModal);

  document.getElementById("btn-archive-save").addEventListener("click", async () => {
    const data = await archiveAction("PATCH", "", {
      title: document.getElementById("archive-title-input").value.trim(),
      icon: document.getElementById("archive-icon-input").value.trim(),
    });
    if (data && data.chat) {
      document.getElementById("archive-title-input").value = data.chat.title;
      document.getElementById("archive-error").style.display = "none";
    }
  });

  document.getElementById("btn-archive-restore").addEventListener("click", async () => {
    const data = await archiveAction("POST", "/restore");
    if (data) {
      closeArchiveModal();
      await loadChatThreads();
    }
  });

  document.getElementById("btn-archive-purge").addEventListener("click", async () => {
    if (Date.now() > archiveState.purgeArmedUntil) {
      archiveState.purgeArmedUntil = Date.now() + 4000;
      renderArchivePurgeButton();
      setTimeout(renderArchivePurgeButton, 4100);
      return;
    }
    archiveState.purgeArmedUntil = 0;
    const data = await archiveAction("DELETE", "");
    if (data) closeArchiveModal();
  });
}

/* ==================== MUSIC (ACE-Step songs) ==================== */
const musicState = { kind: "images", tracks: [], canDelete: false, deleteArmed: null };

function formatDuration(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function songCardHtml(t, opts = {}) {
  const tags = String(t.caption || "")
    .split(",")
    .map((x) => x.trim())
    .filter(Boolean)
    .slice(0, 5)
    .map((x) => `<span class="gallery-tag">${escapeHtml(x)}</span>`)
    .join("");
  const ext = (String(t.url || "").match(/\.(m4a|mp3)$/) || [, "m4a"])[1];
  const filename = `${String(t.title || "pixelbro-song").replace(/[^A-Za-z0-9 _-]/g, "").trim() || "pixelbro-song"}.${ext}`;
  return `
    <div class="song-card">
      <div class="song-card-head">
        <div class="song-icon">♪</div>
        <div class="song-head-text">
          <div class="song-title">${escapeHtml(t.title || "Untitled")}</div>
          <div class="song-sub">${escapeHtml(formatDuration(t.duration_sec))}${opts.meta ? ` · ${opts.meta}` : ""}</div>
        </div>
      </div>
      ${tags ? `<div class="gallery-tags">${tags}</div>` : ""}
      <audio class="song-player" controls preload="none" src="${escapeHtml(t.url)}"></audio>
      <div class="song-actions">
        ${t.lyrics ? `<details class="song-lyrics"><summary>Lyrics</summary><pre>${escapeHtml(t.lyrics)}</pre></details>` : "<span></span>"}
        <div class="song-buttons">
          <a class="btn-outline" href="${escapeHtml(t.url)}" download="${escapeHtml(filename)}">Download</a>
          ${opts.deletable ? `<button type="button" class="btn-outline btn-danger" data-delete-track="${escapeHtml(opts.trackId)}">${opts.armed ? "Tap again to delete" : "Delete"}</button>` : ""}
        </div>
      </div>
    </div>`;
}

/* ==================== VIDEOS (Gallery + chat) ==================== */
const videoState = { videos: [], canDelete: false, deleteArmed: null, ready: null };

function videoCardHtml(v, opts = {}) {
  const filename = `${String(v.title || "pixelbro-video").replace(/[^A-Za-z0-9 _-]/g, "").trim() || "pixelbro-video"}.mp4`;
  return `
    <div class="song-card video-card">
      <div class="song-card-head">
        <div class="song-icon video-icon">▶</div>
        <div class="song-head-text">
          <div class="song-title">${escapeHtml(v.title || "Untitled clip")}</div>
          <div class="song-sub">${escapeHtml(formatDuration(v.duration_sec))}${opts.meta ? ` · ${opts.meta}` : ""}</div>
        </div>
      </div>
      <video class="video-player" controls playsinline preload="${v.poster_url ? "none" : "metadata"}" ${
        v.poster_url ? `poster="${escapeHtml(v.poster_url)}"` : ""
      } src="${escapeHtml(v.url)}"></video>
      <div class="song-actions">
        ${v.prompt ? `<details class="song-lyrics"><summary>Scene prompt</summary><pre>${escapeHtml(v.prompt)}</pre></details>` : "<span></span>"}
        <div class="song-buttons">
          <a class="btn-outline" href="${escapeHtml(v.url)}" download="${escapeHtml(filename)}">Download</a>
          ${opts.deletable ? `<button type="button" class="btn-outline btn-danger" data-delete-video="${escapeHtml(opts.videoId)}">${opts.armed ? "Tap again to delete" : "Delete"}</button>` : ""}
        </div>
      </div>
    </div>`;
}

async function loadVideos() {
  const list = document.getElementById("video-list");
  try {
    const r = await apiFetch("/api/v1/videos");
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const data = await r.json();
    videoState.videos = Array.isArray(data.videos) ? data.videos : [];
    videoState.canDelete = Boolean(data.can_delete);
    videoState.ready = Boolean(data.ready);
  } catch (e) {
    if (list) list.innerHTML = `<div class="gallery-empty">Could not load videos (${escapeHtml(e.message)}).</div>`;
    return;
  }
  renderVideos();
}

function renderVideos() {
  const list = document.getElementById("video-list");
  const countBadge = document.getElementById("gallery-count-badge");
  if (!list) return;
  if (musicState.kind === "videos" && countBadge) {
    const n = videoState.videos.length;
    countBadge.textContent = `${n} VIDEO${n === 1 ? "" : "S"}`;
  }
  const q = (galleryState.query || "").toLowerCase();
  const shown = videoState.videos.filter((v) => !q || [v.title, v.prompt, v.chat_title, v.profile_name].join(" ").toLowerCase().includes(q));
  if (!videoState.videos.length) {
    list.innerHTML = `<div class="gallery-empty">No videos yet. Ask PixelBro to "make a video of…" in chat.${
      videoState.ready === false ? " (The video model isn't downloaded yet: see Models › Storage.)" : ""
    }</div>`;
    return;
  }
  if (!shown.length) {
    list.innerHTML = `<div class="gallery-empty">No videos match “${escapeHtml(galleryState.query)}”.</div>`;
    return;
  }
  list.innerHTML = shown
    .map((v) => {
      const who = [v.profile_name ? `by ${escapeHtml(v.profile_name)}` : "", v.chat_title ? escapeHtml(v.chat_title) : "", escapeHtml(formatGalleryDate(v.created_at))]
        .filter(Boolean)
        .join(" · ");
      return videoCardHtml(
        { ...v, poster_url: v.url.replace(/\.mp4$/, ".jpg") },
        { meta: who, deletable: videoState.canDelete, videoId: v.video_id, armed: videoState.deleteArmed === v.video_id }
      );
    })
    .join("");
}

function removeVideo(videoId) {
  videoState.videos = videoState.videos.filter((v) => v.video_id !== videoId);
  if (musicState.kind === "videos") renderVideos();
  document.querySelectorAll("#chat-stream video.video-player").forEach((el) => {
    if ((el.getAttribute("src") || "").endsWith("/" + videoId)) {
      const card = el.closest(".video-card");
      if (card) card.outerHTML = `<div class="image-deleted-note">Video deleted from the gallery.</div>`;
    }
  });
}

async function loadMusic() {
  const list = document.getElementById("music-list");
  try {
    const r = await apiFetch("/api/v1/music");
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const data = await r.json();
    musicState.tracks = Array.isArray(data.tracks) ? data.tracks : [];
    musicState.canDelete = Boolean(data.can_delete);
  } catch (e) {
    if (list) list.innerHTML = `<div class="gallery-empty">Could not load songs (${escapeHtml(e.message)}).</div>`;
    return;
  }
  renderMusic();
}

function renderMusic() {
  const list = document.getElementById("music-list");
  const countBadge = document.getElementById("gallery-count-badge");
  if (!list) return;
  if (musicState.kind === "music" && countBadge) {
    const n = musicState.tracks.length;
    countBadge.textContent = `${n} SONG${n === 1 ? "" : "S"}`;
  }
  const q = (galleryState.query || "").toLowerCase();
  const shown = musicState.tracks.filter((t) =>
    !q || [t.title, t.caption, t.lyrics, t.chat_title, t.profile_name].join(" ").toLowerCase().includes(q)
  );
  if (!musicState.tracks.length) {
    list.innerHTML = `<div class="gallery-empty">No songs yet. Ask PixelBro to "make a song about…" in chat.</div>`;
    return;
  }
  if (!shown.length) {
    list.innerHTML = `<div class="gallery-empty">No songs match “${escapeHtml(galleryState.query)}”.</div>`;
    return;
  }
  list.innerHTML = shown
    .map((t) => {
      const who = [t.profile_name ? `by ${escapeHtml(t.profile_name)}` : "", t.chat_title ? escapeHtml(t.chat_title) : "", escapeHtml(formatGalleryDate(t.created_at))]
        .filter(Boolean)
        .join(" · ");
      return songCardHtml(t, {
        meta: who,
        deletable: musicState.canDelete,
        trackId: t.track_id,
        armed: musicState.deleteArmed === t.track_id,
      });
    })
    .join("");
}

function removeMusicTrack(trackId) {
  musicState.tracks = musicState.tracks.filter((t) => t.track_id !== trackId);
  if (musicState.kind === "music") renderMusic();
  document.querySelectorAll("#chat-stream audio.song-player").forEach((el) => {
    if ((el.getAttribute("src") || "").endsWith("/" + trackId)) {
      const card = el.closest(".song-card");
      if (card) card.outerHTML = `<div class="image-deleted-note">Song deleted from the gallery.</div>`;
    }
  });
}

function setGalleryKind(kind) {
  musicState.kind = kind;
  document.querySelectorAll(".gallery-kind").forEach((b) => b.classList.toggle("on", b.dataset.kind === kind));
  document.getElementById("gallery-grid").hidden = kind !== "images";
  document.getElementById("music-list").hidden = kind !== "music";
  document.getElementById("video-list").hidden = kind !== "videos";
  const search = document.getElementById("gallery-search");
  if (search) {
    search.placeholder =
      kind === "music" ? "Search titles, styles and lyrics…" : kind === "videos" ? "Search titles and scene prompts…" : "Search prompts, descriptions and tags…";
  }
  if (kind === "music") loadMusic();
  else if (kind === "videos") loadVideos();
  else loadGallery();
}

async function loadMusicSettings() {
  if (!(sessionCtx.is_host || sessionCtx.can_access_admin)) return;
  try {
    const [settings, music] = await Promise.all([
      apiFetch("/api/v1/settings").then((r) => r.json()),
      apiFetch("/api/v1/music").then((r) => r.json()),
    ]);
    const cfg = (settings.models || {}).music || {};
    const sel = document.getElementById("music-model-select");
    const dur = document.getElementById("music-duration-input");
    if (sel && cfg.model_id) sel.value = cfg.model_id;
    if (dur && cfg.duration_sec) dur.value = cfg.duration_sec;
    const badge = document.getElementById("music-install-badge");
    if (badge) {
      badge.textContent = music.installed ? "INSTALLED" : "NOT INSTALLED";
      badge.classList.toggle("badge-ok", Boolean(music.installed));
    }
  } catch (e) {}
}

function initMusicControls() {
  document.querySelectorAll(".gallery-kind").forEach((b) => b.addEventListener("click", () => setGalleryKind(b.dataset.kind)));
  const search = document.getElementById("gallery-search");
  if (search) {
    search.addEventListener("input", () => {
      if (musicState.kind === "music") renderMusic();
      else if (musicState.kind === "videos") renderVideos();
    });
  }
  const vlist = document.getElementById("video-list");
  if (vlist) {
    vlist.addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-delete-video]");
      if (!btn) return;
      const id = btn.dataset.deleteVideo;
      if (videoState.deleteArmed !== id) {
        videoState.deleteArmed = id;
        renderVideos();
        setTimeout(() => { if (videoState.deleteArmed === id) { videoState.deleteArmed = null; renderVideos(); } }, 4000);
        return;
      }
      videoState.deleteArmed = null;
      const r = await apiFetch(`/api/v1/videos/${encodeURIComponent(id)}`, { method: "DELETE" });
      if (r.ok) removeVideo(id);
      else alert("Could not delete the video.");
    });
  }
  const list = document.getElementById("music-list");
  if (list) {
    list.addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-delete-track]");
      if (!btn) return;
      const id = btn.dataset.deleteTrack;
      if (musicState.deleteArmed !== id) {
        musicState.deleteArmed = id;
        renderMusic();
        setTimeout(() => { if (musicState.deleteArmed === id) { musicState.deleteArmed = null; renderMusic(); } }, 4000);
        return;
      }
      musicState.deleteArmed = null;
      const r = await apiFetch(`/api/v1/music/${encodeURIComponent(id)}`, { method: "DELETE" });
      if (r.ok) removeMusicTrack(id);
      else alert("Could not delete the song.");
    });
  }
  const save = document.getElementById("btn-save-music-settings");
  if (save) {
    save.addEventListener("click", async () => {
      const status = document.getElementById("music-settings-status");
      const body = {
        models: {
          music: {
            model_id: document.getElementById("music-model-select").value,
            duration_sec: parseInt(document.getElementById("music-duration-input").value || "90", 10),
          },
        },
      };
      const r = await apiFetch("/api/v1/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      if (status) status.textContent = r.ok ? "Saved." : "Save failed.";
      if (r.ok) loadMusicSettings();
    });
  }
}

/* ==================== IMAGE GALLERY ==================== */
const galleryState = {
  images: [],
  canDelete: false,
  vision: { available: false, model_id: "" },
  stale: true,
  query: "",
  lightboxId: null,
  analyzing: new Set(),
  deleteArmedUntil: 0,
};

function isGalleryTabActive() {
  const tab = document.getElementById("tab-gallery");
  return Boolean(tab && tab.classList.contains("active-tab"));
}

async function loadGallery() {
  const grid = document.getElementById("gallery-grid");
  if (grid && !galleryState.images.length) {
    grid.innerHTML = `<div class="gallery-empty">Loading images…</div>`;
  }
  try {
    const r = await apiFetch("/api/v1/gallery");
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const data = await r.json();
    galleryState.images = Array.isArray(data.images) ? data.images : [];
    galleryState.canDelete = Boolean(data.can_delete);
    galleryState.vision = data.vision || galleryState.vision;
    galleryState.stale = false;
  } catch (e) {
    if (grid) grid.innerHTML = `<div class="gallery-empty">Could not load the gallery (${escapeHtml(e.message)}).</div>`;
    return;
  }
  renderGallery();
  if (galleryState.lightboxId) renderGalleryLightbox();
}

function galleryMatches(img, q) {
  if (!q) return true;
  const hay = [img.prompt, img.description, img.chat_title, img.profile_name, (img.tags || []).join(" ")]
    .join(" ")
    .toLowerCase();
  return q
    .toLowerCase()
    .split(/\s+/)
    .every((w) => hay.includes(w));
}

function formatGalleryDate(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" }) +
    " · " + d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
}

function renderGallery() {
  const grid = document.getElementById("gallery-grid");
  const countBadge = document.getElementById("gallery-count-badge");
  const visionBadge = document.getElementById("gallery-vision-badge");
  if (!grid) return;

  const total = galleryState.images.length;
  if (countBadge && musicState.kind === "images") countBadge.textContent = `${total} IMAGE${total === 1 ? "" : "S"}`;
  if (visionBadge) {
    const v = galleryState.vision || {};
    visionBadge.textContent = v.available ? `VISION: ${String(v.model_id).toUpperCase()}` : "VISION: UNAVAILABLE";
    visionBadge.classList.toggle("badge-ok", Boolean(v.available));
    visionBadge.title = v.available
      ? "The Main Model can see images."
      : `The Main Model (${v.model_id || "none"}) cannot read images. Choose a vision model such as gemma3 as Main Model.`;
  }

  const shown = galleryState.images.filter((img) => galleryMatches(img, galleryState.query));
  if (!total) {
    grid.innerHTML = `<div class="gallery-empty">No images yet. Ask PixelBro to create one in chat.</div>`;
    return;
  }
  if (!shown.length) {
    grid.innerHTML = `<div class="gallery-empty">No images match “${escapeHtml(galleryState.query)}”.</div>`;
    return;
  }

  grid.innerHTML = shown
    .map((img) => {
      const analyzing = galleryState.analyzing.has(img.image_id);
      const caption = img.description || img.prompt || "Untitled image";
      const status = analyzing
        ? `<span class="gallery-status is-busy">Analyzing…</span>`
        : img.description
        ? ""
        : `<span class="gallery-status">Not analyzed</span>`;
      const tags = (img.tags || [])
        .slice(0, 4)
        .map((t) => `<span class="gallery-tag">${escapeHtml(t)}</span>`)
        .join("");
      const source = img.chat_title
        ? `${escapeHtml(img.chat_icon || "💬")} ${escapeHtml(img.chat_title)}${img.chat_locked ? " 🔒" : ""}`
        : "Unlinked image";
      return `
        <button type="button" class="gallery-card" data-image-id="${escapeHtml(img.image_id)}">
          <div class="gallery-thumb">
            <img src="${escapeHtml(img.url)}" alt="${escapeHtml(caption.slice(0, 120))}" loading="lazy" />
            ${status}
          </div>
          <div class="gallery-card-body">
            <div class="gallery-caption">${escapeHtml(caption)}</div>
            ${tags ? `<div class="gallery-tags">${tags}</div>` : ""}
            <div class="gallery-card-meta"><span>${source}</span><span>${escapeHtml(formatGalleryDate(img.created_at))}</span></div>
          </div>
        </button>`;
    })
    .join("");
}

function openGalleryLightbox(imageId) {
  galleryState.lightboxId = imageId;
  galleryState.deleteArmedUntil = 0;
  renderGalleryLightbox();
  const modal = document.getElementById("gallery-lightbox");
  if (modal) modal.classList.add("open");
}

function closeGalleryLightbox() {
  galleryState.lightboxId = null;
  const modal = document.getElementById("gallery-lightbox");
  if (modal) modal.classList.remove("open");
}

function renderGalleryLightbox() {
  const img = galleryState.images.find((i) => i.image_id === galleryState.lightboxId);
  if (!img) {
    closeGalleryLightbox();
    return;
  }
  const analyzing = galleryState.analyzing.has(img.image_id);
  document.getElementById("lightbox-title").textContent = img.chat_title || "Image";
  const imgEl = document.getElementById("lightbox-img");
  imgEl.src = img.url;
  imgEl.alt = img.description || img.prompt || "Generated image";

  const tags = (img.tags || []).map((t) => `<span class="gallery-tag">${escapeHtml(t)}</span>`).join("");
  const visionBlock = img.description
    ? `<div class="lightbox-section">
         <div class="lightbox-label">PixelBro sees</div>
         <div class="lightbox-text">${escapeHtml(img.description)}</div>
         ${tags ? `<div class="gallery-tags">${tags}</div>` : ""}
       </div>`
    : `<div class="lightbox-section"><div class="lightbox-label">PixelBro sees</div>
         <div class="lightbox-text muted">${analyzing ? "Analyzing this image…" : "Not analyzed yet."}</div></div>`;
  const promptBlock = img.prompt
    ? `<div class="lightbox-section"><div class="lightbox-label">Prompt</div><div class="lightbox-text">${escapeHtml(img.prompt)}</div></div>`
    : "";
  const facts = [
    img.profile_name ? `Created by ${escapeHtml(img.profile_name)}` : "",
    escapeHtml(formatGalleryDate(img.created_at)),
    img.model_id ? `Model ${escapeHtml(img.model_id)}` : "",
  ].filter(Boolean);
  document.getElementById("lightbox-meta").innerHTML =
    visionBlock + promptBlock + `<div class="lightbox-facts">${facts.join(" · ")}</div>`;

  const dl = document.getElementById("btn-lightbox-download");
  dl.href = img.url;
  dl.setAttribute("download", img.image_id);

  const analyzeBtn = document.getElementById("btn-lightbox-analyze");
  analyzeBtn.disabled = analyzing || !galleryState.vision.available;
  analyzeBtn.textContent = analyzing ? "Analyzing…" : img.description ? "Re-analyze" : "Analyze with PixelBro";
  analyzeBtn.title = galleryState.vision.available ? "" : "The Main Model cannot read images.";

  const delBtn = document.getElementById("btn-lightbox-delete");
  delBtn.style.display = galleryState.canDelete ? "" : "none";
  delBtn.textContent = Date.now() < galleryState.deleteArmedUntil ? "Tap again to delete" : "Delete";
}

async function analyzeGalleryImage(imageId) {
  if (galleryState.analyzing.has(imageId)) return;
  galleryState.analyzing.add(imageId);
  renderGallery();
  if (galleryState.lightboxId === imageId) renderGalleryLightbox();
  try {
    const r = await apiFetch(`/api/v1/gallery/${encodeURIComponent(imageId)}/analyze`, { method: "POST" });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      alert(data.detail || "Image analysis failed.");
    } else if (data.image) {
      mergeGalleryImage(data.image);
    }
  } finally {
    galleryState.analyzing.delete(imageId);
    renderGallery();
    if (galleryState.lightboxId === imageId) renderGalleryLightbox();
  }
}

async function deleteGalleryImage(imageId) {
  // Two-step confirm that works on touch screens: first tap arms, second tap within 4s deletes.
  if (Date.now() > galleryState.deleteArmedUntil) {
    galleryState.deleteArmedUntil = Date.now() + 4000;
    renderGalleryLightbox();
    setTimeout(() => {
      if (galleryState.lightboxId === imageId) renderGalleryLightbox();
    }, 4100);
    return;
  }
  galleryState.deleteArmedUntil = 0;
  const r = await apiFetch(`/api/v1/gallery/${encodeURIComponent(imageId)}`, { method: "DELETE" });
  if (!r.ok) {
    const data = await r.json().catch(() => ({}));
    alert(data.detail || "Could not delete image.");
    return;
  }
  removeGalleryImage(imageId);
}

function mergeGalleryImage(updated) {
  const idx = galleryState.images.findIndex((i) => i.image_id === updated.image_id);
  if (idx === -1) {
    galleryState.stale = true;
    if (isGalleryTabActive()) loadGallery();
    return;
  }
  // Keep chat/profile labels from the list payload; take fresh analysis fields.
  galleryState.images[idx] = Object.assign({}, galleryState.images[idx], {
    description: updated.description,
    tags: updated.tags,
    vision_model: updated.vision_model,
    analyzed_at: updated.analyzed_at,
  });
}

function removeGalleryImage(imageId) {
  galleryState.images = galleryState.images.filter((i) => i.image_id !== imageId);
  if (galleryState.lightboxId === imageId) closeGalleryLightbox();
  renderGallery();
  document.querySelectorAll("#chat-stream .generated-img-wrap img").forEach((el) => {
    if ((el.getAttribute("src") || "").endsWith("/" + imageId)) {
      const wrap = el.closest(".generated-img-wrap");
      const regen = wrap && wrap.nextElementSibling;
      if (regen && regen.querySelector("[data-regen-prompt]")) regen.remove();
      if (wrap) wrap.outerHTML = `<div class="image-deleted-note">Image deleted from the gallery.</div>`;
    }
  });
}

function handleGalleryEvent(data) {
  if (data.deleted_image_id) {
    removeGalleryImage(data.deleted_image_id);
  } else if (data.image) {
    mergeGalleryImage(data.image);
    renderGallery();
    if (galleryState.lightboxId === data.image.image_id) renderGalleryLightbox();
  }
}

function initGalleryControls() {
  const grid = document.getElementById("gallery-grid");
  if (grid) {
    grid.addEventListener("click", (e) => {
      const card = e.target.closest(".gallery-card");
      if (card) openGalleryLightbox(card.dataset.imageId);
    });
  }
  const search = document.getElementById("gallery-search");
  if (search) {
    search.addEventListener("input", () => {
      galleryState.query = search.value.trim();
      renderGallery();
    });
  }
  const modal = document.getElementById("gallery-lightbox");
  if (modal) {
    modal.addEventListener("click", (e) => {
      if (e.target === modal) closeGalleryLightbox();
    });
  }
  const closeBtn = document.getElementById("btn-close-lightbox");
  if (closeBtn) closeBtn.addEventListener("click", closeGalleryLightbox);
  const analyzeBtn = document.getElementById("btn-lightbox-analyze");
  if (analyzeBtn) {
    analyzeBtn.addEventListener("click", () => {
      if (galleryState.lightboxId) analyzeGalleryImage(galleryState.lightboxId);
    });
  }
  const delBtn = document.getElementById("btn-lightbox-delete");
  if (delBtn) {
    delBtn.addEventListener("click", () => {
      if (galleryState.lightboxId) deleteGalleryImage(galleryState.lightboxId);
    });
  }
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && galleryState.lightboxId) closeGalleryLightbox();
  });
}

/* ==================== HELPERS ==================== */
// Turns FastAPI/Pydantic validation details into one readable line per field.
function formatValidationErrors(detail) {
  if (!Array.isArray(detail)) return typeof detail === "string" ? detail : JSON.stringify(detail);
  return detail
    .map((d) => {
      const field = Array.isArray(d.loc) ? String(d.loc[d.loc.length - 1]).replace(/_/g, " ") : "field";
      const label = field.charAt(0).toUpperCase() + field.slice(1);
      if (d.type === "string_too_long" && d.ctx && d.ctx.max_length) {
        return `${label} is too long (max ${d.ctx.max_length} characters).`;
      }
      return `${label}: ${d.msg || "invalid value"}`;
    })
    .join("\n");
}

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
