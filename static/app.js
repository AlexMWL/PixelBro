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
// Follow new output only while the reader is at the bottom. Scrolling up (finger, wheel or scrollbar)
// unpins it; coming back to the bottom or sending a message pins it again.
let chatPinnedToBottom = true;
let chatTouching = false;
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
  initSecurityLogClear();
  initUserProfileControls();
  initChatScrollTracking();
  initChatThreadControls();
  initGalleryControls();
  initMusicControls();
  initMusicPlayer();
  initGuestCodeControls();
  initArchiveControls();
  initMessageMenu();
  initPreferencesPanel();
  initLegionPanel();
  initNetworkPanel();
  initLegionUpdates();
  initAiGen();
  initStudioPanel();
  initElevationPanel();
  initMindscape();
  initThemeSwitcher();
  initSettingsSections();
  initPeopleView();
  initSentinelPanel();
  initSheetSwipe();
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

      // iOS Home Screen apps (seen on iOS 26) can size the page a status-bar height short of the screen,
      // leaving a band below the tab bar the page can't draw into; styles.css fits the tab bar to it.
      const portrait = window.innerHeight >= window.innerWidth;
      const screenTall = portrait ? Math.max(screen.width, screen.height) : Math.min(screen.width, screen.height);
      const shortBy = screenTall - document.documentElement.clientHeight;
      const fixShort = navigator.standalone === true && !isKeyboard && shortBy > 0 && shortBy <= 80;
      document.documentElement.style.setProperty("--ios-short", `${fixShort ? shortBy : 0}px`);
      document.documentElement.classList.toggle("ios-short-viewport", fixShort);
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
          ".quick-chips-bar, .msg-body pre, .role-sheet-body, .file-viewer-body, textarea, select"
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
  document.getElementById("btn-stop")?.addEventListener("click", stopActiveReply);
  initFileLibrary();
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
        await loadSecurityGateMonitor();  // keeps the event-type filter applied
      }
    });
  }
  const logFilter = document.getElementById("security-log-filter");
  if (logFilter) {
    logFilter.addEventListener("change", () => {
      securityLogFilter = logFilter.value;
      try { localStorage.setItem("pixelbro_security_log_filter", securityLogFilter); } catch (_) {}
      loadSecurityGateMonitor();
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
// Header button for a device the host allowed: switches OP (second host) mode on or off, then reloads
function initOpModeButton() {
  const btn = document.getElementById("btn-op-mode");
  if (!btn) return;
  const allowed = Boolean(sessionCtx.can_op) && !sessionCtx.is_physical_host;
  btn.hidden = !allowed;
  if (!allowed) return;
  const on = Boolean(sessionCtx.op_mode);
  btn.classList.toggle("is-on", on);
  btn.querySelector(".op-mode-label").textContent = on ? "Exit OP mode" : "Enter OP mode";
  btn.title = on ? "You have host controls. Tap to go back to a normal device." : "Get host controls on this device";
  if (btn.dataset.bound) return;
  btn.dataset.bound = "1";
  btn.addEventListener("click", async () => {
    const entering = !sessionCtx.op_mode;
    if (entering && !confirm("Enter OP mode? This device gets host controls until you exit.")) return;
    btn.disabled = true;
    try {
      const r = await apiFetch("/api/v1/auth/op-mode", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: entering }),
      });
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof body.detail === "string" ? body.detail : `HTTP ${r.status}`);
      location.reload();
    } catch (e) {
      alert(`Couldn't ${entering ? "enter" : "exit"} OP mode: ${e.message}`);
      btn.disabled = false;
    }
  });
}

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

  // A phone in OP mode is a host on purpose (the server only grants it to an allowed, key-bound device)
  if (isTouchDevice && sessionCtx.is_host && !sessionCtx.op_mode) {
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
  if (sessionCtx.is_physical_host && previewBtn && !previewBtn.dataset.bound) {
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

function isBrainServer() {
  return sessionCtx.server_role === "brain";
}

function applyPermissionsAndDOMVisibility() {
  initOpModeButton();
  setTimeout(refreshSettingsNav, 0);
  const isHost = Boolean(sessionCtx.is_host);
  const canAdmin = Boolean(sessionCtx.is_host || sessionCtx.can_access_admin);
  const canShowCode = Boolean(sessionCtx.is_host || sessionCtx.can_show_code);

  // Strict Host-Only elements (Shutdown buttons, Remote Devices & Permissions tab)
  document.querySelectorAll(".strict-host-only").forEach((el) => {
    el.style.display = isHost ? "" : "none";
  });
  // The Mac's own controls (power off, mobile preview) stay off OP-mode phones
  document.querySelectorAll(".physical-host-only").forEach((el) => {
    if (!sessionCtx.is_physical_host) el.style.display = "none";
  });
  // PixelBro's brain on a server (backend/cluster.py): the Mac is one of its tools, so its local-server controls
  // (power off, Ollama address, LAN and router notes) don't apply; network-only parts show instead
  const brain = isBrainServer();
  document.body.classList.toggle("server-brain", brain);
  document.querySelectorAll(".local-server-only").forEach((el) => { if (brain) el.style.display = "none"; });
  document.querySelectorAll(".brain-only").forEach((el) => { if (!brain) el.style.display = "none"; });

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
  // 2026-12-03: every desktop browser gets the full-window layout (desktop.css), not only the host's; phones, small
  // windows and touch-only tablets (no mouse or trackpad) keep the touch layout and its gestures, as before.
  // What each device may see is still decided by applyPermissionsAndDOMVisibility.
  const mq = (q) => Boolean(window.matchMedia && window.matchMedia(q).matches);
  const touchOnly = mq("(pointer: coarse)") && !mq("(any-pointer: fine)");
  const useRemoteMode = isSmallScreen || hostPreviewingRemote || (touchOnly && !sessionCtx.is_host);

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
      badge.textContent = "HOST";
    }
  }

  const canAdmin = Boolean(sessionCtx.is_host || sessionCtx.can_access_admin);
  const activeTab = document.querySelector(".tab-view.active-tab");
  if (activeTab) {
    if ((activeTab.id === "tab-devices" || activeTab.id === "tab-network") && !sessionCtx.is_host) {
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
    const mkEl = (tag, text) => {
      const el = document.createElement(tag);
      el.textContent = text;
      return el;
    };
    const tier = Number(g.cooldown_tier) || 0;
    if (isLocked) {
      warnBox.style.background = "rgba(var(--danger-rgb),0.16)";
      warnBox.style.borderColor = "var(--red-bright)";
      warnBox.style.color = "var(--danger-text)";
      warnBox.replaceChildren(
        document.createTextNode("🚨 "),
        mkEl("strong", `SECURITY GATE LOCKED (TIER ${tier} COOLDOWN):`),
        document.createTextNode(" Failed attempts: "),
        mkEl("b", String(failed)),
        document.createTextNode(". Cooldown enforced globally across all networks/IPs.")
      );
    } else if (failed >= 10) {
      warnBox.style.background = "rgba(var(--danger-rgb),0.18)";
      warnBox.style.borderColor = "var(--red-bright)";
      warnBox.style.color = "var(--danger-text)";
      warnBox.replaceChildren(
        document.createTextNode("🚨 "),
        mkEl("strong", `FINAL ATTEMPT WARNING (${rem} ATTEMPT LEFT):`),
        document.createTextNode(` You have already reached ${failed} failed attempts. `),
        mkEl("b", "1 more failed attempt"),
        document.createTextNode(" will immediately start "),
        mkEl("b", `Tier ${nextTier} Cooldown (${String(nextLabel)})`),
        document.createTextNode("!")
      );
    } else if (failed > 0) {
      const isUrgent = rem <= 3;
      warnBox.style.background = isUrgent ? "rgba(var(--danger-rgb),0.15)" : "rgba(var(--amber-rgb),0.14)";
      warnBox.style.borderColor = isUrgent ? "var(--red-bright)" : "var(--amber-pin)";
      warnBox.style.color = isUrgent ? "var(--danger-text)" : "var(--amber-pin)";
      warnBox.replaceChildren(
        document.createTextNode("⚠️ "),
        mkEl("strong", "ATTEMPTS WARNING:"),
        document.createTextNode(" "),
        mkEl("b", `${rem} attempt${rem === 1 ? "" : "s"} remaining`),
        document.createTextNode(` before Security Gate lockout (${failed}/10 failed attempts).`)
      );
    } else {
      warnBox.style.background = "rgba(var(--amber-rgb),0.1)";
      warnBox.style.borderColor = "var(--amber-pin)";
      warnBox.style.color = "var(--amber-pin)";
      warnBox.replaceChildren(
        document.createTextNode("🛡️ "),
        mkEl("strong", "SECURITY GATE ARMED:"),
        document.createTextNode(" "),
        mkEl("b", "10 attempts remaining"),
        document.createTextNode(" before lockout. After 10 failed attempts, each subsequent failed attempt escalates cooldown.")
      );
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

// Event type shown in the security log (remembered on this device); "" = all events
let securityLogFilter = (() => { try { return localStorage.getItem("pixelbro_security_log_filter") || ""; } catch (_) { return ""; } })();

const eventTypeLabel = (t) => (t || "").toLowerCase().replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

function renderSecurityEventTypes(types) {
  const sel = document.getElementById("security-log-filter");
  if (!sel || !Array.isArray(types)) return;
  const total = types.reduce((n, t) => n + (t.count || 0), 0);
  // A remembered type that has since left the log still stays selectable, showing it's empty
  const list = securityLogFilter && !types.some((t) => t.event_type === securityLogFilter)
    ? [...types, { event_type: securityLogFilter, count: 0 }]
    : types;
  sel.innerHTML =
    `<option value="">All events (${total})</option>` +
    list.map((t) => `<option value="${escapeHtml(t.event_type)}">${escapeHtml(eventTypeLabel(t.event_type))} (${t.count})</option>`).join("");
  sel.value = securityLogFilter;
}

function renderSecurityAuditLogs(logs) {
  const box = document.getElementById("security-audit-log-list");
  if (!box) return;
  if (!Array.isArray(logs) || logs.length === 0) {
    box.innerHTML = securityLogFilter
      ? `<div style="color:var(--text-muted);">No "${escapeHtml(eventTypeLabel(securityLogFilter))}" events recorded.</div>`
      : `<div style="color:var(--text-muted);">No security gate failures or intrusion events recorded.</div>`;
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
    const q = securityLogFilter ? `?event_type=${encodeURIComponent(securityLogFilter)}` : "";
    const r = await apiFetch(`/api/v1/host/security-gate${q}`);
    if (r.ok) {
      const data = await r.json();
      if (data.security_gate) updateSecurityGateUI(data.security_gate);
      if (data.event_types) renderSecurityEventTypes(data.event_types);
      if (data.audit_logs) renderSecurityAuditLogs(data.audit_logs);
    }
  } catch (e) {}
}

function initSecurityLogClear() {
  const btn = document.getElementById("btn-clear-security-log");
  if (!btn) return;
  btn.addEventListener("click", async () => {
    if (!confirm("Clear the whole intrusion log? This can't be undone (an entry recording that it was cleared stays).")) return;
    btn.disabled = true;
    try {
      const r = await apiFetch("/api/v1/host/security-gate/clear-log", { method: "POST" });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) return alert(data.detail || "Couldn't clear the log.");
      securityLogFilter = "";
      if (data.event_types) renderSecurityEventTypes(data.event_types);
      renderSecurityAuditLogs(data.audit_logs || []);
    } finally {
      btn.disabled = false;
    }
  });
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
      if (lanSpan) lanSpan.textContent = codeData.lan_ip || "this Mac";
      // One address when Wi-Fi and outside use the same name; certificate steps only for a self-signed setup
      const sameUrl = (codeData.lan_url || "") === (codeData.public_url || "");
      const pubRow = document.getElementById("dev-public-row");
      if (pubRow) pubRow.hidden = sameUrl || !codeData.public_url;
      const lanLabel = document.getElementById("dev-lan-label");
      if (lanLabel) lanLabel.textContent = sameUrl ? "Connect at" : "On your Wi-Fi";
      const certDetails = document.getElementById("dev-cert-details");
      if (certDetails) certDetails.hidden = !/^https?:\/\//.test(codeData.trust_url || "");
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
  window.__devicesCache = devices;
  if (!container) return;

  if (devices.length === 0) {
    container.innerHTML = `<div style="font-family:var(--font-mono); font-size:11px; color:var(--text-muted); padding:14px; background:var(--bg-deep); border:1px dashed var(--border-card); border-radius:var(--radius-md);">
      No remote devices paired yet. Open your LAN or Public IP URL on your phone, tablet, or laptop and enter the 8-digit Host Verification Code shown on the left.
    </div>`;
    return;
  }

  const nowSec = Date.now() / 1000;
  const ago = (sec) =>
    sec < 3600 ? `${Math.max(1, Math.round(sec / 60))}m ago`
    : sec < 86400 ? `${Math.round(sec / 3600)}h ago`
    : `${Math.round(sec / 86400)}d ago`;
  // One permission row: a switch, its name and a one-line explanation
  const permRow = (opts) => `
    <label class="device-perm ${opts.on ? "is-on" : ""} ${opts.tone || ""}" title="${escapeHtml(opts.title || "")}">
      <input type="checkbox" class="device-perm-input" ${opts.on ? "checked" : ""} data-change-call="${opts.call}" data-arg="${escapeHtml(opts.arg)}" />
      <span class="device-perm-switch" aria-hidden="true"></span>
      <span class="device-perm-text">
        <span class="device-perm-name">${opts.icon} ${escapeHtml(opts.name)}</span>
        <span class="device-perm-hint">${escapeHtml(opts.hint)}</span>
      </span>
    </label>`;

  container.innerHTML = devices
    .map((d) => {
      const ageSec = Math.max(0, Math.round(nowSec - (d.last_seen_at || 0)));
      const isOnline = ageSec < 30;
      const seenFull = d.last_seen_at ? new Date(d.last_seen_at * 1000).toLocaleString() : "never";
      const isAdmin = Boolean(d.allow_admin);
      const isShowCode = Boolean(d.allow_show_code);
      const isOpAllowed = Boolean(d.allow_op);
      const matchedProf = (userProfilesList || []).find((p) => p.profile_id === (d.profile_id || "usr-host"));
      const profDisplay = matchedProf
        ? `${matchedProf.display_name}${matchedProf.honorific && matchedProf.honorific !== matchedProf.display_name ? ` ("${matchedProf.honorific}")` : ""}`
        : d.profile_name
        ? `${d.profile_name}${d.profile_honorific && d.profile_honorific !== d.profile_name ? ` ("${d.profile_honorific}")` : ""}`
        : "No user";

      const perms = [
        permRow({
          on: isShowCode, icon: "🔑", name: "Show verification code",
          hint: "Can see the code that pairs new devices",
          call: "toggleRemoteDeviceShowCode", arg: d.device_id,
        }),
        permRow({
          on: isAdmin, icon: "🛡️", name: "Admin settings", tone: "tone-green",
          hint: "Models and Settings tabs on this device",
          call: "toggleRemoteDeviceAdmin", arg: d.device_id,
        }),
      ];
      if (sessionCtx.is_physical_host) {
        perms.push(permRow({
          on: isOpAllowed, icon: "👑", name: "Allow OP mode", tone: "tone-yellow",
          hint: "Can switch itself into a second host",
          title: "Lets this device switch itself into a second host with full host controls",
          call: "toggleRemoteDeviceOp", arg: d.device_id,
        }));
      }

      return `
        <div class="device-card ${isAdmin ? "admin-enabled" : ""} ${d.op_mode ? "op-on" : ""}">
          <div class="device-card-head">
            <span class="device-status-dot ${isOnline ? "is-online" : ""}" aria-hidden="true"></span>
            <div class="device-card-title">
              <strong class="device-card-name">${escapeHtml(d.device_name)}</strong>
              <span class="device-card-seen" title="Last seen ${escapeHtml(seenFull)}">${isOnline ? "Active now" : `Seen ${ago(ageSec)}`}</span>
            </div>
            <span class="device-user-pill" title="Signed in as">👤 ${escapeHtml(profDisplay)}</span>
          </div>
          ${sessionCtx.is_host ? `
          <label class="device-signin-row" title="Sign this device in as someone who already has a profile; its old profile's data merges into theirs">
            <span>Signed in as</span>
            <select class="form-select" data-change-call="signInRemoteDevice" data-arg="${escapeHtml(d.device_id)}">
              ${(userProfilesList || []).map((p) => `<option value="${escapeHtml(p.profile_id)}" ${p.profile_id === (d.profile_id || "usr-guest") ? "selected" : ""}>${escapeHtml(p.display_name || p.profile_id)}</option>`).join("")}
            </select>
          </label>` : ""}

          <div class="device-card-chips">
            ${d.key_bound
              ? `<span class="chip-badge badge-ok" title="Login is locked to this device's unexportable key">🔐 Key-locked</span>`
              : `<span class="chip-badge badge-warn" title="Locks to the device on its next HTTPS visit">Awaiting HTTPS key</span>`}
            ${d.op_mode ? `<span class="chip-badge op-active-badge">👑 OP mode on</span>` : ""}
            ${!sessionCtx.is_physical_host && isOpAllowed ? `<span class="chip-badge">👑 OP allowed</span>` : ""}
          </div>

          <div class="device-card-meta">
            <span>IP <code>${escapeHtml(d.last_ip || "Dynamic")}</code></span>
            <span>${d.key_bound ? "Key-signed sessions, 20 min" : "Rotating cookie"}</span>
            <span class="device-card-id">${escapeHtml(d.device_id)}</span>
          </div>

          <div class="device-perms">${perms.join("")}</div>

          <div class="device-card-foot">
            <button type="button" class="btn-outline device-revoke-btn" data-call="revokeRemoteDeviceById" data-arg="${escapeHtml(d.device_id)}">✕ Revoke</button>
          </div>
        </div>`;
    })
    .join("");
}

// ---- The server's reply optimizer (Settings) ----
async function loadOptimizerPanel(post) {
  const body = document.getElementById("optimizer-body");
  const toggle = document.getElementById("optimizer-enabled");
  if (!body || !sessionCtx.is_host) return;
  let o;
  try {
    const r = await apiFetch("/api/v1/optimizer", post ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(post) } : {});
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    o = await r.json();
  } catch (e) {
    body.textContent = `Couldn't load the optimizer (${e.message}).`;
    return;
  }
  if (toggle) {
    toggle.checked = !!o.enabled;
    toggle.disabled = !o.available;
    toggle.onchange = () => loadOptimizerPanel({ enabled: toggle.checked });
  }
  const when = (t) => (t ? new Date(t * 1000).toLocaleString() : "never");
  const people = (o.people || []).map((p) => `
    <div class="optimizer-person">
      <div class="optimizer-person-head">
        <strong>${escapeHtml(p.name)}</strong>
        <span class="chip-badge">${p.score != null ? `Fit ${p.score}/10` : "Not scored"}</span>
        ${p.trial ? `<span class="chip-badge badge-warn">Trying a new guide</span>` : ""}
        ${p.target_words ? `<span class="chip-badge">~${p.target_words} words</span>` : ""}
        ${p.emoji ? `<span class="chip-badge">Emojis: ${escapeHtml(p.emoji)}</span>` : ""}
        <button type="button" class="btn-outline optimizer-reset" data-pid="${escapeHtml(p.profile_id)}">Start over</button>
      </div>
      ${(p.guide || []).length ? `<ul class="optimizer-guide">${p.guide.map((g) => `<li>${escapeHtml(g)}</li>`).join("")}</ul>` : `<p class="muted">No guide yet.</p>`}
      ${(p.avoid_phrases || []).length ? `<p class="muted">Filtered out: ${p.avoid_phrases.map((x) => `“${escapeHtml(x)}”`).join(", ")}</p>` : ""}
      ${(p.notes?.problems || []).length ? `<details><summary>Latest review</summary><p><b>Problems:</b> ${p.notes.problems.map(escapeHtml).join("; ")}</p>${(p.notes.works || []).length ? `<p><b>Works:</b> ${p.notes.works.map(escapeHtml).join("; ")}</p>` : ""}</details>` : ""}
      <p class="muted small">Updated ${escapeHtml(when(p.updated_at))}</p>
    </div>`).join("");
  const sm = o.server_model || {}, ds = o.dossiers || {};
  body.innerHTML = `
    <div class="optimizer-status">
      <span>Server model: ${sm.running ? "loaded" : sm.available ? "starting…" : "not installed"}${sm.running ? ` · ${sm.busy ? `busy${sm.current ? ` (${escapeHtml(sm.current)})` : ""}` : "idle"} · ${sm.requests || 0} jobs since start` : ""}</span>
      <span>Dossiers: ${ds.current ? `updating ${escapeHtml(ds.current)}` : ds.unread_messages ? `${ds.unread_messages} older messages still to read` : "up to date"}${ds.updates ? ` · ${ds.updates} updates` : ""}</span>
    </div>
    <div class="optimizer-status">
      <span>${o.available ? `Optimizer model: ${escapeHtml(o.model || "")}` : "The optimizer's model isn't installed on this server."}</span>
      <span>${o.running ? `Working${o.current ? `: studying ${escapeHtml(o.current)}` : "…"}` : `Last pass: ${escapeHtml(when(o.last_pass))} · every ${o.every_min} min`}</span>
      ${o.last_error ? `<span class="accent-warn">${escapeHtml(o.last_error)}</span>` : ""}
      ${o.enabled && !o.running ? `<button type="button" class="btn-outline" id="optimizer-run">Run a pass now</button>` : ""}
    </div>
    ${people || `<p class="muted">Nothing learned yet: each person needs a few new replies first.</p>`}`;
  document.getElementById("optimizer-run")?.addEventListener("click", () => loadOptimizerPanel({ run_now: true }));
  body.querySelectorAll(".optimizer-reset").forEach((b) => b.addEventListener("click", () => {
    if (confirm("Forget this person's reply guide and start over?")) loadOptimizerPanel({ reset_profile_id: b.dataset.pid });
  }));
}

// Signs a paired device in as an existing person, folding its old profile into theirs (Access › device card)
window.signInRemoteDevice = async function (deviceId, _checked, el) {
  const target = el.value;
  const devs = window.__devicesCache || [];
  const dev = devs.find((d) => d.device_id === deviceId) || {};
  const old = dev.profile_id || "usr-guest";
  const name = (pid) => ((userProfilesList || []).find((p) => p.profile_id === pid) || {}).display_name || pid;
  const devName = dev.device_name || "this device";
  if (!target || target === old) return;
  const shared = devs.some((d) => d.device_id !== deviceId && (d.profile_id || "usr-guest") === old);
  let merge = false;
  if (old !== "usr-host" && old !== "usr-guest" && !shared) {
    merge = confirm(`Sign ${devName} in as ${name(target)} and merge ${name(old)} into it?\n\n`
      + `${name(old)}'s chats, pictures, songs, reminders and dossier notes move to ${name(target)}, and ${name(old)} is removed. This can't be undone.\n\n`
      + `Cancel to just switch instead.`);
    if (!merge && !confirm(`Just switch ${devName} to ${name(target)} and keep ${name(old)} as it is?`)) { el.value = old; return; }
  } else if (!confirm(`Sign ${devName} in as ${name(target)}?`)) { el.value = old; return; }
  const r = await apiFetch(`/api/v1/devices/${deviceId}/sign-in`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ profile_id: target, merge }),
  });
  if (r.ok) {
    await loadHostVerificationCodeAndDevices();
    await loadUserProfiles();
    appendLiveTrace("DEVICE_SIGNED_IN_AS", `${devName} is now ${name(target)}${merge ? ` (merged ${name(old)})` : ""}`);
  } else {
    el.value = old;
    alert(`Couldn't sign the device in (HTTP ${r.status}).`);
  }
};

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

window.toggleRemoteDeviceOp = async function (deviceId, allowOp, checkbox) {
  if (allowOp && !confirm("Allow this device to enter OP mode? While it's on, it has full host controls (except shutting down and granting OP to others).")) {
    if (checkbox) checkbox.checked = false;
    return;
  }
  const r = await apiFetch(`/api/v1/devices/${deviceId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ allow_op: allowOp }),
  });
  if (r.ok) {
    await loadHostVerificationCodeAndDevices();
    appendLiveTrace("DEVICE_PERMISSION_UPDATED", `OP mode ${allowOp ? "allowed" : "removed"} for device ${deviceId}`);
  } else if (checkbox) {
    checkbox.checked = !allowOp;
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
  if ((tabId === "tab-devices" || tabId === "tab-network") && !sessionCtx.is_host) {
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
  if (tabId === "tab-command" && chatPinnedToBottom) requestAnimationFrame(() => snapChatToBottom(800));
  if (tabId === "tab-gallery") {
    const k = musicState.kind;
    if (k === "music") loadMusic();
    else if (k === "videos") loadVideos();
    else if (k === "documents" || k === "uploads") loadLibrary();
    else if (k === "mindscape") loadMindscape();
    else if (k === "aigen") loadAiGen();
    else loadGallery();
  }
  if (tabId === "tab-music") loadMusicPlayer();
  else if (typeof mpRenderMini === "function") mpRenderMini();
  if (tabId === "tab-models") refreshModelsData();
  if (tabId === "tab-settings") {
    loadOptimizerPanel();
    loadPreferencesPanel();
    loadElevationPanel();
    loadStudioPanel();
  }
  if (tabId === "tab-network") {
    loadNetworkPanel();
    loadLegionPanel();
  }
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
  const btnRestartSettings = document.getElementById("btn-settings-restart");
  if (btnRestartSettings) {
    btnRestartSettings.addEventListener("click", () => {
      if (!confirm("Restart PixelBro? Every connected device reloads, and anything being generated is cancelled.")) return;
      btnRestartSettings.disabled = true;
      btnRestartSettings.textContent = "Restarting…";
      triggerHostServerRestart().finally(() => {
        if (btnRestartSettings.isConnected && btnRestartSide && !btnRestartSide.disabled) {
          btnRestartSettings.disabled = false;
          btnRestartSettings.textContent = "Restart server";
        }
      });
    });
  }

  const openModal = () => {
    if (!sessionCtx.is_host || !modal) return;
    modal.classList.add("open");
  };

  if (btnSide) btnSide.addEventListener("click", openModal);
  if (btnHead) btnHead.addEventListener("click", openModal);
  const btnShutdownSettings = document.getElementById("btn-settings-shutdown");
  if (btnShutdownSettings) btnShutdownSettings.addEventListener("click", openModal);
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
        renderShutdownScreen("PixelBro has powered off and unloaded its models.");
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
      } else if (msg.type === "security_audit_changed") {
        // Something was added to (or cleared from) the intrusion log: refresh it wherever it's shown
        if (sessionCtx.is_host || sessionCtx.can_access_admin) await loadSecurityGateMonitor();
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
          if (msg.data.role === "assistant") {
            streamingChats.delete(msgChatId);
            syncStopButton();
          }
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
        if (msg.data && Array.isArray(msg.data.replying)) {
          replyingChats = msg.data.replying;
          syncStopButton();
        }
      } else if (msg.type === "ai_creation" || msg.type === "studio_status") {
        if (isGalleryTabActive() && musicState.kind === "aigen") loadAiGen();
        if (msg.type === "studio_status" && document.getElementById("studio-panel")) loadStudioPanel();
      } else if (msg.type === "elevation_status" || msg.type === "elevation_log" || msg.type === "mindscape_updated") {
        handleElevationEvent(msg.type, msg.data || {});
      } else if (msg.type === "library_updated") {
        if (musicState.kind === "documents" || musicState.kind === "uploads") loadLibrary();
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
      } else if (msg.type === "facts_updated") {
        // Someone's facts changed (a "remember that…" in chat, the server's dossier keeper, another device's edit)
        const fpid = msg.data && msg.data.profile_id;
        if (fpid && (peopleState.facts[fpid] || peopleState.selected === fpid)) loadFacts(fpid, true);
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
        // OP permission changed for this device: reload so the host controls appear or go away cleanly
        if (msg.data && msg.data.device_id && msg.data.device_id === sessionCtx.device_id &&
            (Boolean(msg.data.allow_op) !== Boolean(sessionCtx.can_op) || (sessionCtx.op_mode && !msg.data.op_mode))) {
          location.reload();
          return;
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
        if (sessionCtx.is_host) loadSentinel();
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
      } else if (msg.type === "verify_update") {
        applyVerify(msg.data);
        renderModelsPage();
        if (!msg.data.running) loadSanityLogs();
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

// Telemetry arrives every second or two on every device: only touch the DOM when the content really changed
function setText(el, text) {
  if (el && el.textContent !== text) el.textContent = text;
}
function setHtml(el, html) {
  if (el && el.__html !== html) {
    el.__html = html;
    el.innerHTML = html;
  }
}

// The paired Legion's hardware (detected on the PC) and live load, in the HUD under the Mac's memory
function renderLegionHud(lg) {
  const card = document.getElementById("legion-hud");
  const label = document.getElementById("legion-hud-label");
  if (!card) return;
  const show = !!(lg && lg.paired);
  card.hidden = !show;
  if (label) label.hidden = !show;
  if (!show) return;
  const gpu = lg.gpu || {};
  const sys = lg.system || {};
  const state = lg.checking ? "CHECKING" : !lg.online ? "OFFLINE" : lg.paused ? "PAUSED" : lg.busy ? "WORKING" : "READY";
  setText(document.getElementById("legion-hud-name"), String(lg.name || "Legion").toUpperCase());
  const upd = document.getElementById("legion-hud-update");
  if (upd) upd.hidden = !(lg.update_available && sessionCtx.is_host && lg.online && !lg.busy);
  const stateEl = document.getElementById("legion-hud-state");
  setText(stateEl, state);
  if (stateEl) stateEl.dataset.state = state.toLowerCase();
  card.classList.toggle("is-offline", !lg.online);

  const hw = lg.online
    ? [
        sys.cpu ? `${sys.cpu}${sys.threads ? ` (${sys.threads} threads)` : ""}` : "",
        gpu.name ? `${gpu.name}${gpu.vram_total_gb ? ` ${gpu.vram_total_gb} GB` : ""}` : "",
        sys.ram_total_gb ? `${sys.ram_total_gb} GB RAM` : "",
        sys.os || "",
      ].filter(Boolean).join(" · ")
    : lg.error || "Not reachable";
  setText(document.getElementById("legion-hud-hw"), hw);

  const num = (v) => (typeof v === "number" && isFinite(v) ? v : null);
  const total = num(gpu.vram_total_gb) || 0;
  const used = total && num(gpu.vram_free_gb) !== null ? Math.max(0, total - gpu.vram_free_gb) : null;
  const pct = total && used !== null ? Math.min(100, Math.round((used / total) * 100)) : 0;
  setText(document.getElementById("legion-hud-vram-pct"), lg.online && used !== null ? `${pct}%` : "--");
  const fill = document.getElementById("legion-hud-vram-fill");
  if (fill) fill.style.width = `${lg.online ? pct : 0}%`;
  const show2 = (id, v) => setText(document.getElementById(id), lg.online && v !== null && v !== "" ? v : "--");
  show2("legion-hud-gpu", num(gpu.util_percent) !== null ? `${Math.round(gpu.util_percent)}%` : null);
  show2("legion-hud-temp", num(gpu.temp_c) !== null ? `${Math.round(gpu.temp_c)}°C` : null);
  show2("legion-hud-power", num(gpu.power_w) !== null ? `${Math.round(gpu.power_w)}${num(gpu.power_limit_w) ? ` / ${Math.round(gpu.power_limit_w)}` : ""} W` : null);
  show2("legion-hud-vram", used !== null && total ? `${used.toFixed(1)} / ${total} GB` : null);
  show2("legion-hud-cpu", num(sys.cpu_percent) !== null ? `${Math.round(sys.cpu_percent)}%` : null);
  show2("legion-hud-ram", num(sys.ram_used_gb) !== null ? `${sys.ram_used_gb} / ${sys.ram_total_gb} GB` : null);

  let activity = "";
  if (lg.checking) activity = "Looking for it on the network…";
  else if (!lg.online) activity = "Its jobs go to the other devices until it's back.";
  else if (lg.paused) activity = "Paused on the PC: its jobs go to the other devices.";
  else if (lg.busy) activity = `${lg.busy.label || "Working"}${lg.waiting ? ` · ${lg.waiting} waiting` : ""}`;
  else {
    const held = [];
    const loaded = lg.loaded || {};
    if (loaded.image) held.push(`${loaded.image.split("/").pop()} (${loaded.image_offload ? "RAM, offloaded" : "in VRAM"})`);
    if (loaded.music) held.push("ACE-Step");
    (loaded.ollama || []).forEach((m) => held.push(m));
    activity = held.length ? `Idle · holding ${held.join(", ")}` : "Idle · GPU free";
  }
  setText(document.getElementById("legion-hud-activity"), activity);
}

// The brain's own server (when PixelBro runs on a VPS) and every extra device in the Pixel Network
function fmtUptime(sec) {
  if (!sec) return "--";
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`;
}
function fmtRate(mb) {
  if (typeof mb !== "number") return "--";
  return mb >= 1 ? `${mb.toFixed(1)} MB/s` : `${Math.round(mb * 1000)} KB/s`;
}
function renderServerHud(data) {
  const card = document.getElementById("server-hud");
  const label = document.getElementById("server-hud-label");
  if (!card) return;
  const sv = data.server;
  const show = !!sv;
  card.hidden = !show;
  if (label) label.hidden = !show;
  if (!show) return;
  setText(document.getElementById("server-hud-name"), String(sv.hostname || "Server").toUpperCase());
  setText(document.getElementById("server-hud-hw"), [sv.os, sv.cores ? `${sv.cores} vCPU` : "", sv.total_gb ? `${sv.total_gb} GB RAM` : "", "no models: orchestration only"].filter(Boolean).join(" · "));
  const pct = Math.round(sv.percent || 0);
  setText(document.getElementById("server-hud-mem-pct"), `${pct}%`);
  const fill = document.getElementById("server-hud-mem-fill");
  if (fill) fill.style.width = `${Math.min(100, pct)}%`;
  setText(document.getElementById("server-hud-cpu"), `${Math.round(sv.cpu_percent || 0)}%`);
  setText(document.getElementById("server-hud-load"), (sv.load || []).length ? sv.load.map((x) => x.toFixed(2)).join(" ") : "--");
  setText(document.getElementById("server-hud-ram"), `${sv.used_gb} / ${sv.total_gb} GB`);
  const disk = sv.disk || {};
  setText(document.getElementById("server-hud-disk"), disk.total_gb ? `${Math.round(disk.percent)}% of ${Math.round(disk.total_gb)} GB` : "--");
  setText(document.getElementById("server-hud-net"), `↓${fmtRate(sv.net_down_mb_s)} ↑${fmtRate(sv.net_up_mb_s)}`);
  setText(document.getElementById("server-hud-uptime"), fmtUptime(sv.uptime_sec));
  const online = [data.mac_online ? (data.mac_name || "Mac") : "", data.legion && data.legion.online ? (data.legion.name || "Legion") : "",
    ...(data.devices || []).filter((d) => d.online).map((d) => d.name)].filter(Boolean);
  setText(document.getElementById("server-hud-activity"),
    `PixelBro itself uses ${sv.pixelbro_rss_gb} GB · ${online.length ? `working with ${online.join(", ")}` : "no device online: nothing can run models right now"}`);
}
function renderNetworkHud(devices) {
  const list = document.getElementById("network-hud-list");
  const label = document.getElementById("network-hud-label");
  if (!list) return;
  const devs = Array.isArray(devices) ? devices : [];
  if (label) label.hidden = !devs.length;
  const html = devs.map((d) => {
    const g = d.gpu || {}, sys = d.system || {}, t = d.telemetry || {}, um = t.unified_memory || {};
    const state = !d.online ? "OFFLINE" : d.paused ? "PAUSED" : d.busy ? "WORKING" : "READY";
    const hw = d.online
      ? [d.kind === "mac" ? (t.chip || "Mac") : sys.cpu, g.name ? `${g.name}${g.vram_total_gb ? ` ${g.vram_total_gb} GB` : ""}` : "",
         sys.ram_total_gb ? `${sys.ram_total_gb} GB RAM` : um.total_gb ? `${um.total_gb} GB unified memory` : ""].filter(Boolean).join(" · ")
      : d.error || "Not reachable";
    const rawMemPct = d.kind === "mac" ? um.percent : g.vram_total_gb ? Math.round(((g.vram_total_gb - (g.vram_free_gb || 0)) / g.vram_total_gb) * 100) : null;
    const memPct = rawMemPct != null && isFinite(Number(rawMemPct)) ? Math.max(0, Math.min(100, Math.round(Number(rawMemPct)))) : null;
    const act = !d.online ? "Its jobs go to the other devices until it's back." : d.busy ? (d.busy.label || "Working") : "Idle";
    return `<div class="memory-die-card legion-hud net-hud-card${d.online ? "" : " is-offline"}">
      <div class="memory-die-title"><span>${escapeHtml(String(d.name || "Device").toUpperCase())}</span><span class="legion-hud-state" data-state="${state.toLowerCase()}">${state}</span></div>
      <div class="hud-hw-line">${escapeHtml(hw)}</div>
      <div class="legion-hud-vram-row"><span>${d.kind === "mac" ? "UNIFIED MEMORY" : "VIDEO MEMORY"}</span><span>${d.online && memPct != null ? `${memPct}%` : "--"}</span></div>
      <div class="mem-bar-track"><div class="mem-bar-fill ${d.kind === "mac" ? "" : "legion-bar-fill"}" style="width:${d.online && memPct != null ? memPct : 0}%"></div></div>
      <div class="legion-hud-activity">${escapeHtml(act)}</div></div>`;
  }).join("");
  setHtml(list, html);
}

const ROLE_HUD_NAMES = { main: "Chat", coding: "Coding", reasoning: "Deep reasoning", diffusion: "Pictures", music: "Songs",
  video: "Video", standby: "Backup chat", vision: "Vision" };

// Header, side rail and the Network tab's summary: how many devices of the Pixel Network are online
function networkDevices(data) {
  if (data.role !== "brain") return [];
  const list = [{ name: data.mac_name || "Mac", online: !!data.mac_online }];
  if (data.legion && data.legion.paired) list.push({ name: data.legion.name || "Legion", online: !!data.legion.online });
  (data.devices || []).forEach((d) => list.push({ name: d.name, online: !!d.online }));
  return list;
}
function renderNetworkHeader(data) {
  const devs = networkDevices(data);
  const online = devs.filter((d) => d.online);
  const tag = data.role === "brain" ? `${online.length} OF ${devs.length} DEVICES ON` : String(data.chip || "Mac").toUpperCase();
  setText(document.getElementById("brand-tag"), tag);
  const sub = document.getElementById("network-summary");
  if (sub) {
    const sv = data.server || {};
    setText(sub, data.role === "brain"
      ? `Brain on ${sv.hostname || "the server"} · ${online.length ? `${online.map((d) => d.name).join(", ")} online` : "no device online: nothing can run models right now"}`
      : `PixelBro runs on this Mac${data.legion && data.legion.paired ? `, with ${data.legion.name || "the Legion"} as its GPU helper` : ""}.`);
  }
}
// Network tab › Server: the machine PixelBro itself runs on
function renderServerPanel(data) {
  const box = document.getElementById("server-panel-stats");
  if (!box) return;
  const sv = data.server;
  const stat = (t, v) => `<div class="mem-stat-box"><div class="mem-stat-title">${t}</div><div class="mem-stat-val">${escapeHtml(v)}</div></div>`;
  if (sv) {
    setText(document.getElementById("server-panel-title"), `Server · ${sv.hostname || "brain"}`);
    setText(document.getElementById("server-panel-hw"), [sv.os, sv.cores ? `${sv.cores} vCPU` : "", sv.total_gb ? `${sv.total_gb} GB RAM` : ""].filter(Boolean).join(" · "));
    const disk = sv.disk || {};
    setHtml(box, stat("CPU", `${Math.round(sv.cpu_percent || 0)}%`) + stat("MEMORY", `${sv.used_gb} / ${sv.total_gb} GB`) +
      stat("DISK", disk.total_gb ? `${Math.round(disk.percent)}% of ${Math.round(disk.total_gb)} GB` : "--") +
      stat("NETWORK", `↓${fmtRate(sv.net_down_mb_s)} ↑${fmtRate(sv.net_up_mb_s)}`) + stat("UPTIME", fmtUptime(sv.uptime_sec)) +
      stat("PIXELBRO USES", `${sv.pixelbro_rss_gb} GB`));
  } else {
    const um = data.unified_memory || {};
    setText(document.getElementById("server-panel-title"), "Server · this Mac");
    setText(document.getElementById("server-panel-hw"), [data.chip, data.cpu_cores ? `${data.cpu_cores} cores` : "", um.total_gb ? `${um.total_gb} GB unified memory` : ""].filter(Boolean).join(" · "));
    setHtml(box, stat("CPU", `${Math.round(data.cpu_percent || 0)}%`) + stat("MEMORY", `${um.used_gb} / ${um.total_gb} GB`) +
      stat("MODELS LOADED", String((data.resident_models || []).length)));
  }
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

  const brain = data.role === "brain";
  const macOff = brain && !data.mac_online;
  setText(document.getElementById("mem-pct-label"), macOff ? "--" : `${um.percent}%`);
  const fillEl = document.getElementById("mem-bar-fill");
  if (fillEl) fillEl.style.width = `${macOff ? 0 : Math.min(100, um.percent)}%`;
  setText(document.getElementById("mem-used-val"), macOff ? "--" : `${um.used_gb} GB`);
  setText(document.getElementById("mem-free-val"), macOff ? "--" : `${um.available_gb} GB`);
  setText(document.getElementById("mem-total-val"), macOff || !um.total_gb ? "--" : `${um.total_gb} GB`);
  setText(document.getElementById("cpu-load-val"), macOff ? "--" : `${data.cpu_percent || 0}%`);
  const macCard = document.getElementById("mac-hud");
  if (macCard) macCard.classList.toggle("is-offline", macOff);
  setText(document.getElementById("mac-hud-label"), brain ? "MAC" : "THIS MAC · PIXELBRO RUNS HERE");
  setText(document.getElementById("mac-hud-name"), String((brain ? data.mac_name : "") || "Mac").toUpperCase());
  const macState = document.getElementById("mac-hud-state");
  const macBusy = (data.active_slots || []).some((x) => x && x !== "none");
  setText(macState, macOff ? "OFFLINE" : macBusy ? "WORKING" : "READY");
  if (macState) macState.dataset.state = macOff ? "offline" : macBusy ? "working" : "ready";
  if (macOff) {
    setText(document.getElementById("mac-hud-hw"), "Not reachable: chat, pictures and songs go to the other devices; video waits for a Mac.");
  } else {
    setText(document.getElementById("mac-hud-hw"), [data.chip, data.cpu_cores ? `${data.cpu_cores} cores` : "", um.total_gb ? `${um.total_gb} GB unified memory` : ""].filter(Boolean).join(" · "));
  }
  setText(document.getElementById("resident-label"), brain ? "LOADED ON THE MAC" : "LOADED IN MEMORY");
  renderLegionHud(data.legion);
  renderServerHud(data);
  renderNetworkHud(data.devices);
  renderNetworkHeader(data);
  renderServerPanel(data);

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

  setText(busLabel, simpleStatusText);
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
    if (running) label = slot === "standby" ? "ANSWERING" : "WORKING";
    else if (slot === "main") label = heavy ? "UNLOADED" : "READY";
    else if (slot === "standby" && heavy) label = "COVERING CHAT";
    else if (slot === "music" && musicEngine.warm) label = "WARM";
    setText(st, label);
  });
  setText(
    document.getElementById("ic-state-music"),
    activeSlots.includes("music") ? "Composing a song…" : musicEngine.warm ? "Engine loaded on the Mac, idle" : "Songs with sung lyrics"
  );
  setText(document.getElementById("ic-state-video"), activeSlots.includes("video") ? "Rendering a clip…" : brain ? "Short clips with sound (Mac only)" : "Short clips with sound");
  setText(
    document.getElementById("ic-state-standby"),
    activeSlots.includes("standby") ? "Answering a message now" : heavy ? "Handling chat until the chat model is back" : "Covers chat during big jobs"
  );
  if (data.standby_model_id) setText(document.getElementById("ic-model-standby"), data.standby_model_id);
  const banner = document.getElementById("hud-mode-banner");
  if (banner) {
    banner.hidden = !heavy;
    if (heavy) {
      setHtml(banner, `<strong>Big job:</strong> ${escapeHtml(data.heavy_task || "in progress")}. The chat model is unloaded; backup chat answers meanwhile${
        data.standby_model_id ? ` (${escapeHtml(data.standby_model_id)})` : ""
      }.`);
    }
  }

  const resList = document.getElementById("resident-models-list");
  const models = data.resident_models || [];
  setText(document.getElementById("resident-count-badge"), `${models.length} LOADED`);
  if (resList) {
    if (models.length === 0) {
      setHtml(resList, `<div style="color:var(--text-muted);">${brain && !data.mac_online ? "The Mac is offline." : "No models loaded right now. They load when a job needs them."}</div>`);
    } else {
      setHtml(resList, models
        .map(
          (m) => `
        <div style="display:flex; justify-content:space-between; align-items:center; padding:7px 10px; background:var(--bg-deep); border:1px solid var(--red-dim); border-radius:var(--radius-sm); margin-bottom:6px; box-shadow:var(--shiny-specular);">
          <div>
            <div style="color:var(--text-primary); font-weight:700;">${escapeHtml(m.name)}</div>
            <div style="font-size:9px; color:var(--amber-pin);">${escapeHtml(m.runtime)}</div>
          </div>
          <span class="chip-badge">${m.memory_gb ? escapeHtml(String(m.memory_gb)) + " GB" : "RESIDENT"}</span>
        </div>`
        )
        .join(""));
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

function shouldFollowChat() {
  return chatPinnedToBottom && !chatTouching;
}

function followChatToBottom() {
  const stream = document.getElementById("chat-stream");
  if (stream) stream.scrollTop = stream.scrollHeight;
}

// While a reply streams below the reader, offer a way back down without counting it as new yet.
function showRespondingScrollIndicator() {
  if (unreadNewMessagesCount > 0) return;
  const btn = document.getElementById("new-message-scroll-btn");
  const label = document.getElementById("new-message-scroll-label");
  if (label) label.textContent = "RESPONDING…";
  if (btn) btn.style.display = "inline-flex";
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
  chatPinnedToBottom = true;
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
    let lastTop = stream.scrollTop;
    stream.addEventListener(
      "scroll",
      () => {
        const top = stream.scrollTop;
        if (isChatStreamNearBottom(40)) {
          chatPinnedToBottom = true;
          hideNewMessageScrollIndicator();
        } else if (top < lastTop - 2) {
          // Content only grows at the bottom, so an upward move is always the reader's own scroll.
          chatPinnedToBottom = false;
        }
        lastTop = top;
      },
      { passive: true }
    );
    stream.addEventListener("wheel", (e) => { if (e.deltaY < 0) chatPinnedToBottom = false; }, { passive: true });
    stream.addEventListener("touchstart", () => { chatTouching = true; }, { passive: true });
    const endTouch = () => {
      chatTouching = false;
      if (isChatStreamNearBottom(40)) chatPinnedToBottom = true;
    };
    stream.addEventListener("touchend", endTouch, { passive: true });
    stream.addEventListener("touchcancel", endTouch, { passive: true });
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
  const savedExpanded = localStorage.getItem("pixelbro_chat_rail_expanded") !== "0";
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
          data-call="switchActiveChat" data-arg="${escapeHtml(c.chat_id)}"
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
  syncStopButton();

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

function chatOwnedByMe(thread) {
  return Boolean(sessionCtx.is_host || (thread && thread.owner_profile_id === (sessionCtx.profile_id || "usr-host")));
}

function openIndividualChatSettingsModal() {
  const activeThread = chatThreadsList.find((c) => c.chat_id === activeChatId);
  if (!activeThread) return;

  const isMainChat = activeThread.chat_id === "chat-main";
  // Locking, making private and clearing take a chat away from everyone else: its owner or the Host only (the server checks too)
  const ownsChat = chatOwnedByMe(activeThread);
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
    lockRow.style.display = isMainChat || !ownsChat ? "none" : "flex";
  }
  if (lockCheck) {
    lockCheck.checked = isMainChat ? false : Boolean(activeThread.is_locked);
    lockCheck.disabled = isMainChat || Boolean(activeThread.is_ephemeral);
  }
  if (ephemeralRow) {
    ephemeralRow.style.display = isMainChat || !ownsChat ? "none" : "flex";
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
    btnClearModal.style.display = isMainChat || !ownsChat ? "none" : "inline-block";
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

  const changes = { title: newTitle, icon: newIcon };
  if (chatOwnedByMe(activeThread)) {
    changes.is_locked = newLocked;
    changes.is_ephemeral = newEphemeral;
  }
  const r = await apiFetch(`/api/v1/chats/${encodeURIComponent(activeChatId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(changes),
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

async function loadMessages(aroundId = 0) {
  const r = await apiFetch(
    `/api/v1/messages?chat_id=${encodeURIComponent(activeChatId)}${aroundId ? `&around=${aroundId}` : ""}`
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
  hideNewMessageScrollIndicator();
  if (aroundId && revealChatMessage(aroundId)) return;
  chatPinnedToBottom = true;
  snapChatToBottom();
}

// "Find in chat": centre a message and flash it; again as pictures above it finish loading and push it down
function revealChatMessage(messageId) {
  const card = document.querySelector(`#chat-stream .msg-card[data-message-id="${messageId}"]`);
  if (!card) return false;
  chatPinnedToBottom = false;
  const centre = () => card.scrollIntoView({ block: "center", behavior: "auto" });
  centre();
  [150, 600, 1500].forEach((ms) => setTimeout(() => { if (!chatPinnedToBottom) centre(); }, ms));
  card.classList.remove("find-flash");
  void card.offsetWidth;
  card.classList.add("find-flash");
  setTimeout(() => card.classList.remove("find-flash"), 3200);
  return true;
}

async function findInChat(kind, itemId, btn) {
  const label = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "Finding…"; }
  try {
    const r = await apiFetch(`/api/v1/gallery/find_in_chat?kind=${encodeURIComponent(kind)}&item_id=${encodeURIComponent(itemId)}`);
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      if (btn) {
        btn.textContent = r.status === 404 ? "Chat no longer exists" : "Couldn't find it";
        setTimeout(() => { btn.textContent = label; btn.disabled = false; }, 2500);
      }
      return;
    }
    if (document.getElementById("gallery-lightbox")?.classList.contains("open")) closeGalleryLightbox();
    chatPinnedToBottom = false;
    if (d.chat_id !== activeChatId) {
      activeChatId = d.chat_id;
      localStorage.setItem("pixelbro_active_chat_id", activeChatId);
      renderChatThreadsBar();
      syncStopButton();
    }
    highestRenderedMessageId = 0;
    switchTab("tab-command");
    await loadMessages(d.message_id || d.result_id);
    if (btn) { btn.textContent = label; btn.disabled = false; }
  } catch (_) {
    if (btn) { btn.textContent = label; btn.disabled = false; }
  }
}

document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-find-kind][data-find-id]");
  if (!b || b.disabled) return;
  e.preventDefault();
  e.stopPropagation();
  findInChat(b.dataset.findKind, b.dataset.findId, b);
});

// Opening a channel lands on its newest message instantly (no smooth scroll from the top), and stays there while
// pictures and long replies finish laying out, unless the reader scrolls up in the meantime.
function snapChatToBottom(settleMs = 2500) {
  const stream = document.getElementById("chat-stream");
  if (!stream) return;
  const snap = () => {
    if (!chatPinnedToBottom) return;
    const prev = stream.style.scrollBehavior;
    stream.style.scrollBehavior = "auto";
    stream.scrollTop = stream.scrollHeight;
    stream.style.scrollBehavior = prev;
  };
  snap();
  requestAnimationFrame(snap);
  stream.querySelectorAll("img, video").forEach((el) => {
    if (!(el.complete || el.readyState >= 1)) {
      el.addEventListener("load", snap, { once: true });
      el.addEventListener("loadedmetadata", snap, { once: true });
    }
  });
  const until = Date.now() + settleMs;
  if (window.ResizeObserver) {
    const ro = new ResizeObserver(() => (Date.now() < until ? snap() : ro.disconnect()));
    Array.from(stream.children).forEach((c) => ro.observe(c));
    setTimeout(() => ro.disconnect(), settleMs);
  }
}

// Copy buttons next to read-only fields (Devices › connect address, certificate details)
document.addEventListener("click", (e) => {
  const copyBtn = e.target.closest("[data-copy-from]");
  if (copyBtn) {
    const field = document.getElementById(copyBtn.dataset.copyFrom);
    if (!field || !field.value) return;
    const done = (ok) => {
      copyBtn.textContent = ok ? "Copied" : "Selected";  // if copying is blocked, leave it selected to copy by hand
      setTimeout(() => (copyBtn.textContent = "Copy"), 1600);
    };
    const legacyCopy = () => {
      field.focus();
      field.select();
      let ok = false;
      try { ok = document.execCommand("copy"); } catch (_) {}
      done(ok);
    };
    if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(field.value).then(() => done(true), legacyCopy);
    else legacyCopy();
  }
});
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
const JOB_ICONS = { studio: "🕹️", movie: "🎞️", video: "🎬", music: "🎵", diffusion: "🎨", reasoning: "🔬", coding: "💻", standby: "🛟" };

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
  if (m < 90) return `About ${m} min left`;
  const h = Math.floor(m / 60), mm = m % 60;
  return `About ${h} h${mm ? ` ${mm} min` : ""} left`;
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

// Keep one DOM node per job and patch it, instead of re-rendering the list every second.
// spec(j) -> { shape, html, update(el) }: the node is rebuilt only when its shape changes
// (status, labels), and update() writes the parts that tick (bar width, time left).
function syncJobNodes(container, list, spec) {
  const existing = new Map([...container.children].map((el) => [el.dataset.jobKey, el]));
  let prev = null;
  list.forEach((j) => {
    const s = spec(j);
    let el = existing.get(j.id);
    existing.delete(j.id);
    if (!el || el.dataset.jobShape !== s.shape) {
      const tpl = document.createElement("template");
      tpl.innerHTML = s.html.trim();
      const fresh = tpl.content.firstElementChild;
      fresh.dataset.jobKey = j.id;
      fresh.dataset.jobShape = s.shape;
      if (el) {
        fresh.classList.add("job-no-anim");  // a status change shouldn't replay the entrance
        const oldFill = el.querySelector(".job-bar span");
        const newFill = fresh.querySelector(".job-bar span");
        if (oldFill && newFill && oldFill.style.width) newFill.style.width = oldFill.style.width;
        el.replaceWith(fresh);
      }
      el = fresh;
    }
    s.update(el);
    const want = prev ? prev.nextElementSibling : container.firstElementChild;
    if (want !== el) container.insertBefore(el, want);
    prev = el;
  });
  existing.forEach((el) => el.remove());
}

// Swap in each new draft only once it has loaded, so the picture never blanks between steps
function updateJobDraft(el, j) {
  const img = el.querySelector(".job-preview img");
  if (!img || !j.preview_url) return;
  const want = `${j.preview_url}?v=${j.preview_rev || 0}`;
  if (img.dataset.want === want) return;
  img.dataset.want = want;
  const next = new Image();
  next.onload = () => {
    if (img.dataset.want !== want) return; // a newer draft arrived meanwhile
    img.src = want;
    img.hidden = false;
    const wait = el.querySelector(".job-preview-wait");
    if (wait) wait.hidden = true;
  };
  next.src = want;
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
  // Patch bubbles in place (rebuilding them every tick replays their pop-in animation)
  syncJobNodes(dock, [...tucked].reverse(), (j) => {
    const p = jobProgressNow(j);
    const deg = p == null ? 0 : Math.round(p * 360);
    const state = j.status === "failed" ? "is-failed" : j.status === "done" ? "is-done" : p == null ? "is-indeterminate" : "";
    const tip = `${j.label}${j.profile_name ? ` for ${j.profile_name}` : ""}: ${j.status === "done" ? "done" : j.stage || "working"}`;
    return {
      shape: `${state}|${j.status === "done" ? "✓" : JOB_ICONS[j.kind] || "⚙️"}|${tip}`,
      html: `
        <button type="button" class="job-bubble ${state}" data-expand-job="${escapeHtml(j.id)}" title="${escapeHtml(tip)}" aria-label="${escapeHtml(tip)}. Tap to expand.">
          <span class="job-bubble-icon">${j.status === "done" ? "✓" : JOB_ICONS[j.kind] || "⚙️"}</span>
        </button>`,
      update: (el) => el.style.setProperty("--p", `${deg}deg`),
    };
  });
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
      const stopBtn = e.target.closest("[data-stop-job]");
      if (stopBtn) {
        e.stopPropagation();
        const kind = stopBtn.dataset.jobKind;
        const what = { diffusion: "image", music: "song", video: "video", coding: "coding answer", reasoning: "deep-reasoning answer" }[kind] || "task";
        const question = kind === "movie" ? "Stop this movie? The shots finished so far are stitched together and posted." : `Cancel this ${what}?`;
        if (!confirm(question)) return;
        stopBtn.disabled = true;
        stopBtn.textContent = kind === "movie" ? "Stopping…" : "Cancelling…";
        apiFetch(`/api/v1/jobs/${encodeURIComponent(stopBtn.dataset.stopJob)}/stop`, { method: "POST" })
          .then((r) => { if (!r.ok) r.json().then((d) => alert(d.detail || "Couldn't cancel it.")).catch(() => {}); })
          .catch(() => {});
        return;
      }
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
  // Newest first, so a standby reply that starts during a long job sits on top of it.
  // Cards are patched in place: only the bar width and the note change each tick, so nothing blinks.
  syncJobNodes(stack, [...jobs].reverse(), (j) => {
    const who = j.profile_name ? ` for ${escapeHtml(j.profile_name)}` : "";
    const title = j.title ? `<span class="job-title">${escapeHtml(j.title)}</span>` : "";
    let barClass = "";
    let pct = 100;
    let note = j.stage || "";
    if (j.status === "done") {
      note = "Done ✓";
    } else if (j.status === "failed") {
      barClass = "is-failed";
      note = "Didn't finish. See the chat for details.";
    } else if (j.status === "working" && j.estimate_sec) {
      const elapsed = (j.elapsed_sec || 0) + drift;
      pct = Math.min(97, (elapsed / j.estimate_sec) * 100);
      const left = j.estimate_sec - elapsed;
      note += ` · ${left > 0 ? formatRemaining(left) : "Taking a little longer than usual…"}`;
    } else {
      barClass = "is-indeterminate";
      if (j.status === "queued" && j.queue_position) {
        const wait = Math.max(0, (j.starts_in_sec || 0) - drift);
        const ahead = j.queue_position - 1;
        note = `${ahead > 1 ? `${ahead} tasks` : "A task"} ahead · starts ${wait < 45 ? "in under a minute" : `in about ${Math.round(wait / 60)} min`}`;
      }
    }
    // Videos and images show a live draft from the start of the job to the finished result
    const showDraft = (j.kind === "video" || j.kind === "movie" || j.kind === "diffusion") && (j.status === "working" || j.status === "queued");
    // The person who asked for a job (or the Host) can cancel it, waiting or running. A movie stops and keeps the
    // shots finished so far.
    const canStop = !!j.cancellable && j.kind !== "standby" && (j.status === "working" || j.status === "queued")
      && !/^(Stopping|Cancelling)/.test(j.stage || "") && (sessionCtx.is_host || j.profile_id === sessionCtx.profile_id);
    return {
      shape: `${j.status}|${barClass}|${j.label}|${j.profile_name || ""}|${j.title || ""}|${j.chat_id || ""}|${showDraft ? "draft" : ""}|${canStop ? "stop" : ""}|${j.device || ""}`,
      html: `
        <div class="job-alert job-${escapeHtml(j.status)}" ${j.chat_id ? `data-job-chat="${escapeHtml(j.chat_id)}" role="button"` : ""}>
          <div class="job-head">
            <span class="job-icon">${JOB_ICONS[j.kind] || "⚙️"}</span>
            <span class="job-label">${escapeHtml(j.label)}${j.device ? ` · ${escapeHtml(j.device)}` : ""}${who}</span>
            ${title}
            <button type="button" class="job-min-btn" data-minimize-job="${escapeHtml(j.id)}" title="Tuck away" aria-label="Tuck this alert into a bubble">–</button>
          </div>
          ${showDraft ? `
          <figure class="job-preview">
            <div class="job-preview-frame">
              <img alt="Live draft of the ${j.kind === "diffusion" ? "image" : "video"} being made" hidden>
              <span class="job-preview-wait">${j.status === "queued" ? "Waiting its turn" : "Warming up · the first draft appears in a moment"}</span>
            </div>
            <figcaption>Live draft · updates every step</figcaption>
          </figure>` : ""}
          <div class="job-bar ${barClass}"><span></span></div>
          <div class="job-note"></div>
          ${canStop ? `<button type="button" class="job-stop-btn" data-stop-job="${escapeHtml(j.id)}" data-job-kind="${escapeHtml(j.kind)}">${j.kind === "movie" ? "Stop and keep the shots so far" : "Cancel"}</button>` : ""}
        </div>`,
      update: (el) => {
        const fill = el.querySelector(".job-bar span");
        if (fill && barClass !== "is-indeterminate") {
          // Never move backwards: if the estimate grows (a longer clip than the default), the bar just slows down
          const shown = parseFloat(fill.style.width) || 0;
          const w = `${Math.max(pct, Math.min(shown, 97)).toFixed(2)}%`;
          if (fill.style.width !== w) fill.style.width = w;
        }
        const n = el.querySelector(".job-note");
        if (n && n.textContent !== note) n.textContent = note;
        if (showDraft) updateJobDraft(el, j);
      },
    };
  });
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

  const wasNearBottom = shouldFollowChat();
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

// ---- Stop: shown while PixelBro is replying in the open chat (asked for, being written, or still being prepared)
const sendingChats = new Set();
const streamingChats = new Set();
let replyingChats = [];
let stopAskedFor = "";

function chatIsReplying(chatId) {
  return sendingChats.has(chatId) || streamingChats.has(chatId) || replyingChats.includes(chatId);
}

function syncStopButton() {
  const btn = document.getElementById("btn-stop");
  if (!btn) return;
  if (!chatIsReplying(activeChatId) && stopAskedFor === activeChatId) stopAskedFor = "";
  btn.hidden = !chatIsReplying(activeChatId) || stopAskedFor === activeChatId;
}

async function stopActiveReply() {
  const chatId = activeChatId;
  stopAskedFor = chatId;
  syncStopButton();
  try {
    await apiFetch(`/api/v1/chats/${encodeURIComponent(chatId)}/stop_reply`, { method: "POST" });
  } catch (_) {
    stopAskedFor = "";
    syncStopButton();
  }
}

function removeStreamingCards(streamId) {
  document
    .querySelectorAll(streamId ? `[data-stream-id="${streamId}"]` : ".streaming-card")
    .forEach((el) => el.remove());
  if (streamId) delete streamBuffers[streamId];
}

function handleChatStreamEvent(d) {
  if (!d || !sessionCtx.authenticated) return;
  if (d.kind === "abort") streamingChats.delete(d.chat_id || "chat-main");
  else streamingChats.add(d.chat_id || "chat-main");
  syncStopButton();
  if ((d.chat_id || "chat-main") !== activeChatId) return;
  const stream = document.getElementById("chat-stream");
  if (!stream) return;
  if (d.kind === "abort") {
    removeStreamingCards(d.stream_id);
    return;
  }
  if (!d.text) return;
  const follow = shouldFollowChat();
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
      <div class="msg-meta-bar"><span class="msg-badge">PixelBro · writing…</span></div>
      <div class="msg-body"></div>`;
    stream.appendChild(card);
    streamBuffers[d.stream_id] = "";
  }
  streamBuffers[d.stream_id] = (streamBuffers[d.stream_id] || "") + d.text;
  card.querySelector(".msg-body").innerHTML = formatMarkdownLite(streamBuffers[d.stream_id]);
  if (follow) followChatToBottom();
  else showRespondingScrollIndicator();
}

function appendMessageCard(msg, isInitialLoad = false) {
  if (!msg) return;
  const wasNearBottom = isInitialLoad || shouldFollowChat();
  // A reader scrolled up keeps their place: the live card goes only after the final one is in,
  // so the page never shrinks under them in between.
  const replacesStream = !isInitialLoad && msg.role === "assistant";
  if (replacesStream && wasNearBottom) removeStreamingCards();
  if (msg.id && renderedMessageIds.has(msg.id)) {
    if (replacesStream) removeStreamingCards();
    return;
  }
  if (msg.id) {
    renderedMessageIds.add(msg.id);
    if (msg.id > highestRenderedMessageId) {
      highestRenderedMessageId = msg.id;
    }
  }

  const stream = document.getElementById("chat-stream");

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
        const words = { task_added: "Added to the to-do list", task_removed: "Removed from the to-do list", task_completed: "Ticked off",
          fact_saved: "Remembered", fact_forgotten: "Forgot", memory_added: "Saved" };
        const label = words[a.type] || (a.type || "action").replace(/_/g, " ");
        const itemText = (a.item && (a.item.title || a.item.fact || a.item.content)) || "";
        return `${a.type && a.type.startsWith("fact") ? "🧠" : "📌"} <strong>${escapeHtml(label)}:</strong> “${escapeHtml(itemText)}”`;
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
  if (meta.standby) {
    extraHtml += `<div class="standby-note">⏳ Answered by backup chat while PixelBro finishes ${escapeHtml(meta.heavy_task || "a heavy task")}. The full model is back when it's done.</div>`;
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
  if (meta.ai_creation && meta.ai_creation.id) {
    // Something PixelBro made in his studio: its picture (games show a thumbnail) and a button to open it
    const c = meta.ai_creation;
    const thumb = creationThumb(c);
    extraHtml += `<button type="button" class="aigen-msg-card" data-open-creation="${escapeHtml(c.id)}">
      ${thumb ? `<img src="${escapeHtml(thumb)}" alt="" loading="lazy">` : ""}
      <span class="aigen-msg-label">${c.kind === "game" ? "▶ Play" : c.kind === "song" ? "♪ Listen" : "Open"} · ${escapeHtml(c.kind_label || "")} · in Gallery › AI-Gen</span>
    </button>`;
  }
  if (Array.isArray(meta.attachments) && meta.attachments.length) extraHtml += attachmentChipsHtml(meta.attachments);
  if (Array.isArray(meta.files) && meta.files.length) extraHtml += `<div class="msg-files">${meta.files.map((f) => fileCardHtml(f, { compact: true })).join("")}</div>`;
  if (meta.image_deleted) {
    extraHtml += `<div class="image-deleted-note">Image deleted from the gallery.</div>`;
  } else if (meta.image_url) {
    extraHtml += `
      <div class="generated-img-wrap">
        <img src="${escapeHtml(meta.image_url)}" alt="Generated by PixelBro Diffusion Specialist" />
      </div>
      <div style="margin-top:8px;">
        <button type="button" class="btn-outline" style="padding:4px 10px; font-size:10px;" data-regen-prompt="${escapeHtml(meta.translated_prompt || "Regenerate the previous image with a fresh perspective")}" data-call="regenerateImageFromCard">
          🔄 Regenerate
        </button>
      </div>`;
  }

  const speakerTag = profName ? `${profName}${sourceDevice ? ` · ${sourceDevice}` : ""}` : sourceDevice;
  const recipientTag = profName ? ` → ${profName}` : "";
  const ephemeralTag = meta.is_ephemeral ? " · private" : "";
  const slotKey = String(slotLabel || "").toLowerCase();
  const slotWord = { diffusion: "Image" }[slotKey] || `${slotKey.charAt(0).toUpperCase()}${slotKey.slice(1)}`;
  const slotName = slotKey === "main" ? "" : ` · ${slotWord}`;
  const badgeTitle = isUser
    ? `${escapeHtml(speakerTag)}${ephemeralTag}`
    : `PixelBro${escapeHtml(slotName)}${escapeHtml(recipientTag)}${ephemeralTag}`;

  div.innerHTML = `
    <div class="msg-meta-bar">
      <span class="msg-badge">${badgeTitle}</span>
      <span class="msg-meta-right">${escapeHtml(speedStr + timeStr)}<span class="msg-rating">${ratingBadgeHtml(myRating)}</span></span>
    </div>
    <div class="msg-body">${formatMarkdownLite(stripBackendDetails(msg.content))}</div>
    ${extraHtml}
  `;
  stream.appendChild(div);
  if (replacesStream && !wasNearBottom) removeStreamingCards();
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

// Phones show the route picker as a round bubble with just the chosen route's emoji: the real <select> sits
// invisibly on top (so tapping still opens the native picker) and the bubble draws the emoji
function syncRouteIcon() {
  const sel = document.getElementById("route-override");
  const cap = sel && sel.parentElement;
  if (!cap) return;
  const opt = sel.options[sel.selectedIndex];
  cap.dataset.icon = opt ? opt.textContent.trim().split(/\s+/)[0] : "⚡";
}
(() => {
  const sel = document.getElementById("route-override");
  if (sel) { sel.addEventListener("change", syncRouteIcon); syncRouteIcon(); }
})();

window.regenerateImageFromCard = async function (btnEl) {
  const promptText = btnEl.getAttribute("data-regen-prompt") || "Regenerate the previous image";
  const input = document.getElementById("prompt-input");
  const routeSelect = document.getElementById("route-override");
  if (input && routeSelect) {
    input.value = `Generate an image: ${promptText}`;
    routeSelect.value = "diffusion";
    syncRouteIcon();
    document.getElementById("chat-form").requestSubmit();
  }
};

async function onChatSubmit(e) {
  e.preventDefault();
  const input = document.getElementById("prompt-input");
  const routeSelect = document.getElementById("route-override");
  const btn = document.getElementById("btn-send");
  const prompt = input.value.trim();
  if (pendingAttachments.some((a) => a.status === "uploading")) {
    flashAttachTray("Wait for the upload to finish, then send.");
    return;
  }
  const attachments = pendingAttachments.filter((a) => a.file).map((a) => a.file.file_id);
  if (!prompt && !attachments.length) return;

  const boundProfileId = sessionCtx.profile_id || "usr-host";
  input.value = "";
  pendingAttachments.length = 0;
  renderAttachTray();
  btn.disabled = true;
  btn.classList.add("is-sending");
  const sentFrom = activeChatId;
  sendingChats.add(sentFrom);
  syncStopButton();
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
        attachments,
        // Images, songs, videos and other long jobs answer right away and finish in the background (the result
        // arrives over the socket), so the message box is free again while they run
        detach_heavy: true,
      }),
    });
    if (r.status === 401) {
      sessionCtx.authenticated = false;
      await detectDeviceAndApplyMode();
      return;
    }
    const reply = await r.json();
    if (reply && reply.accepted) {
      if (reply.notice && reply.chat_id === activeChatId) appendQueueNotice(reply);
      return;
    }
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
    sendingChats.delete(sentFrom);
    syncStopButton();
  }
}

// "Task already in progress" note under the person's own prompt when their heavy task joins the queue.
// Not a stored message: it only tells this screen; the job card keeps the live place in line.
function appendQueueNotice(info) {
  const stream = document.getElementById("chat-stream");
  if (!stream) return;
  const note = document.createElement("div");
  note.className = "queue-notice";
  note.setAttribute("role", "status");
  note.innerHTML = `<span class="queue-notice-icon">⏳</span><span>${escapeHtml(info.notice)}</span>`;
  const follow = shouldFollowChat();
  stream.appendChild(note);
  if (follow) stream.scrollTop = stream.scrollHeight;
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
  appendLiveTrace("PERSONA_SAVED", "Saved the persona and the chat model's unload/reload setting");
}

/* ==================== MODELS PAGE ==================== */
// One card per job, a sheet to change a job's model (saves immediately), downloads with a progress bar,
// and health-check results. Technical runtime settings live under "Advanced" in each sheet.
const ROLE_META = [
  { key: "main", icon: "🧠", name: "Chat", job: "Talks with you, plans every request and hands work to the jobs below." },
  { key: "coding", icon: "💻", name: "Coding", job: "Writes and reviews code. Loaded only while it's working." },
  { key: "reasoning", icon: "🔬", name: "Deep reasoning", job: "Careful step-by-step logic, math and planning." },
  { key: "diffusion", icon: "🎨", name: "Pictures", job: "Draws and edits pictures from your descriptions." },
  { key: "music", icon: "🎵", name: "Songs", job: "Writes and sings songs with lyrics." },
  { key: "video", icon: "🎬", name: "Video", job: "Makes short video clips with matching sound." },
  { key: "standby", icon: "🛟", name: "Backup chat", job: "Answers while a big job has the chat model unloaded." },
];
const TESTABLE_ROLES = ["main", "coding", "reasoning", "diffusion", "standby", "music", "video"];
const modelsState = {
  telemetry: null, music: null, storage: null, health: {}, healthDetail: {}, sheetRole: null, sheetMode: "models",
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
// Where a job runs in the Pixel Network: GPU helpers set to take it go first, then the Mac (video: the Mac only)
function roleWhere(role, t) {
  if (!t || t.role !== "brain") return "";
  const helpers = [];
  if (t.legion && t.legion.paired && (t.legion.roles || {})[role]) helpers.push(t.legion.name || "Legion");
  (t.devices || []).forEach((d) => { if (d.kind === "worker" && (d.roles || {})[role]) helpers.push(d.name); });
  if (role === "video") return "Runs on the Mac";
  if (role === "main") return "Runs on the Mac (a GPU helper's backup chat if no Mac is online)";
  return helpers.length ? `${helpers.join(", ")} first, then the Mac` : "Runs on the Mac";
}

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

  const where = roleWhere(role, t);
  if (where) chips.push({ kind: "info", text: where });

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
          <button type="button" class="btn-outline" data-open-settings="${rm.key}">Settings</button>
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
  const st = modelsState.storage || {};
  setText(document.getElementById("storage-desc"), isBrainServer()
    ? `Models on ${st.where || "the Mac"}${st.reachable === false ? " (offline right now, so only its chat models from the last check are listed)" : ""}. Download or remove chat models here; picture, song and video models download on the device that runs them the first time they're used. GPU helpers keep their own models (Network tab). A model a job is using can't be removed.`
    : "Every model on this Mac. Download image and music models now instead of waiting for first use, or remove ones you don't need. A model a job is using can't be removed.");
  renderSettingsPanel();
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
      const brainMedia = isBrainServer() && r.kind !== "ollama";
      if (pulling) action = `<button type="button" class="btn-outline" disabled>Downloading ${modelsState.pulling.pct ?? 0}%</button>`;
      // On the brain's server only chat models are managed here; the others download on the Mac when first used
      else if (brainMedia) action = `<span class="installed-note">${r.downloaded ? "On the Mac" : "Downloads when first used"}</span>`;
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
          description: known ? known.description : "Already downloaded on the Mac.",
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

// Advanced options per job. One list drives both the form and readAdvanced, so they can't drift apart.
const TEXT_ADVANCED = [
  { key: "temperature", label: "Creativity (temperature)", type: "number", min: 0, max: 2, step: 0.05, hint: "Lower = focused and predictable, higher = more varied." },
  { key: "top_p", label: "Top-p", type: "number", min: 0.05, max: 1, step: 0.05 },
  { key: "repeat_penalty", label: "Repetition penalty", type: "number", min: 1, max: 2, step: 0.05 },
  { key: "max_tokens", label: "Max reply length (tokens, 0 = no limit)", type: "number", min: 0, max: 32768, step: 64 },
  { key: "keep_alive_min", label: "Keep loaded after use (minutes)", type: "number", min: 0, max: 240, step: 1, roles: ["main", "standby"] },
  { key: "provider", label: "Runtime", type: "select", options: [["ollama", "Ollama (recommended)"], ["llama_cpp", "llama.cpp server"]] },
  { key: "ctx_size", label: "Context window (tokens)", type: "number", min: 512, max: 131072, step: 1024 },
  { key: "kv_cache_type", label: "KV cache precision", type: "select", options: [["q8_0", "8-bit (recommended)"], ["q4_0", "4-bit (smallest)"], ["f16", "16-bit (full)"]] },
  { key: "n_cpu_moe", label: "MoE layers kept in CPU RAM", type: "number", min: 0, max: 999, step: 1 },
  { key: "gguf_path", label: ".gguf file (llama.cpp only)", type: "text", span: true, placeholder: "/Users/you/models/model.gguf" },
];
const ADVANCED_FIELDS = {
  diffusion: [
    { key: "provider", label: "Runtime", type: "select", options: [["diffusion_mps", "Apple Metal (Diffusers)"], ["builtin_synth", "Built-in renderer (no download)"]] },
    { key: "steps", label: "Steps", type: "number", min: 1, max: 100, step: 1, hint: "SDXL-Turbo looks best at 1–4." },
    { key: "guidance_scale", label: "Guidance", type: "number", min: 0, max: 20, step: 0.5 },
    { key: "width", label: "Width (px)", type: "number", min: 64, max: 1536, step: 64 },
    { key: "height", label: "Height (px)", type: "number", min: 64, max: 1536, step: 64 },
    { key: "seed", label: "Seed (blank = random)", type: "seed" },
    { key: "negative_prompt", label: "Avoid (negative prompt)", type: "text", span: true },
  ],
  music: [
    { key: "inference_steps", label: "Steps", type: "number", min: 1, max: 100, step: 1, hint: "Turbo: 8. SFT: around 50." },
    { key: "guidance_scale", label: "Guidance", type: "number", min: 1, max: 15, step: 0.5 },
    { key: "bpm", label: "Tempo (BPM, 0 = automatic)", type: "number", min: 0, max: 240, step: 1 },
    { key: "key_scale", label: "Key", type: "select", options: [["", "Automatic"], ...["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"].flatMap((k) => [[`${k} major`, `${k} major`], [`${k} minor`, `${k} minor`]])] },
    { key: "time_signature", label: "Time signature", type: "select", options: [["", "Automatic"], ["4", "4/4"], ["3", "3/4"], ["2", "2/4"], ["6", "6/8"]] },
    { key: "vocal_language", label: "Vocal language", type: "select", options: [["en", "English"], ["es", "Spanish"], ["fr", "French"], ["de", "German"], ["it", "Italian"], ["pt", "Portuguese"], ["ja", "Japanese"], ["ko", "Korean"], ["zh", "Chinese"], ["ru", "Russian"], ["nl", "Dutch"], ["unknown", "Any / instrumental"]] },
    { key: "thinking", label: "Plan melody from lyrics first (better, slower)", type: "toggle", span: true },
    { key: "infer_method", label: "Sampler", type: "select", options: [["ode", "ODE (clean, default)"], ["sde", "SDE (turbo model only: makes noise with SFT and Base)"]] },
    { key: "seed", label: "Seed (blank = random)", type: "seed" },
  ],
  video: [
    { key: "frame_rate", label: "Frame rate", type: "select", options: [["24", "24 fps (film, faster)"], ["30", "30 fps (smoother, slower)"]], number: true },
    { key: "seed", label: "Seed (blank = random)", type: "seed" },
    { key: "audio", label: "Generate sound", type: "toggle" },
    { key: "low_ram", label: "Low-memory mode (slower, frees memory for chat)", type: "toggle", span: true },
  ],
};

function advancedFields(role) {
  return (ADVANCED_FIELDS[role] || TEXT_ADVANCED).filter((f) => !f.roles || f.roles.includes(role));
}

function advancedFieldHtml(f, cfg) {
  const v = cfg[f.key];
  const span = f.span ? ' class="span-2"' : "";
  const hint = f.hint ? `<small class="adv-hint">${escapeHtml(f.hint)}</small>` : "";
  if (f.type === "select") {
    const opts = f.options
      .map(([val, label]) => `<option value="${escapeHtml(val)}" ${String(v ?? "") === String(val) ? "selected" : ""}>${escapeHtml(label)}</option>`)
      .join("");
    return `<label${span}>${escapeHtml(f.label)}<select class="form-select" data-adv="${f.key}">${opts}</select>${hint}</label>`;
  }
  if (f.type === "toggle") {
    return `<label class="adv-toggle${f.span ? " span-2" : ""}"><input type="checkbox" data-adv="${f.key}" ${v ? "checked" : ""} /> ${escapeHtml(f.label)}</label>`;
  }
  if (f.type === "seed") {
    const seedVal = v != null && isFinite(Number(v)) && Number(v) >= 0 ? String(Math.floor(Number(v))) : "";
    return `<label${span}>${escapeHtml(f.label)}<input type="number" class="form-input" data-adv="${escapeHtml(f.key)}" min="0" step="1" placeholder="Random" value="${escapeHtml(seedVal)}" />${hint}</label>`;
  }
  if (f.type === "text") {
    return `<label${span}>${escapeHtml(f.label)}<input type="text" class="form-input" data-adv="${escapeHtml(f.key)}" value="${escapeHtml(v ?? "")}" placeholder="${escapeHtml(f.placeholder || "")}" spellcheck="false" />${hint}</label>`;
  }
  const numVal = v != null && v !== "" && isFinite(Number(v)) ? String(Number(v)) : "";
  return `<label${span}>${escapeHtml(f.label)}<input type="number" class="form-input" data-adv="${escapeHtml(f.key)}" min="${escapeHtml(String(f.min ?? ""))}" max="${escapeHtml(String(f.max ?? ""))}" step="${escapeHtml(String(f.step ?? ""))}" value="${escapeHtml(numVal)}" />${hint}</label>`;
}

function speedSettingHtml(role, cfg) {
  const safeRole = safeSettingsRole(role);
  const v = cfg.speed === "quick" ? "quick" : "detailed";
  const hint = safeRole === "music"
    ? "Detailed uses the studio-quality model (about 20 minutes for a 3-minute song). Quick uses the fast model: a song of up to a minute in a few minutes."
    : "Detailed uses the size and length below. Quick renders 512×320, 5-second clips in a fraction of the time.";
  return `<div class="sheet-group-label">Quick or detailed</div>
    <select class="form-select" data-speed="${escapeHtml(safeRole)}">
      <option value="detailed" ${v === "detailed" ? "selected" : ""}>Detailed (best quality, slower)</option>
      <option value="quick" ${v === "quick" ? "selected" : ""}>Quick (faster, simpler)</option>
    </select>
    <p class="sheet-hint">${hint} Saying "quick" or "detailed" in a request overrides this.</p>`;
}

function lengthSettingsHtml(role, cfg) {
  const safeRole = safeSettingsRole(role);
  const musicDur = Number(cfg.duration_sec) || 90;
  const videoDur = Number(cfg.duration_sec) || 4;
  return `
    ${
      safeRole === "music"
        ? `<div class="sheet-group-label">Song length</div>
           <div class="sheet-range">
             <input type="range" min="15" max="300" step="5" value="${musicDur}" data-music-duration />
             <output data-music-duration-label>${escapeHtml(formatDuration(musicDur))}</output>
           </div>
           <p class="sheet-hint">Every song is this long unless the request names a length, like "a 30 second jingle".</p>
           ${speedSettingHtml("music", cfg)}`
        : ""
    }
    ${
      safeRole === "video"
        ? `<div class="sheet-group-label">Clip length</div>
           <div class="sheet-range">
             <input type="range" min="2" max="20" step="1" value="${videoDur}" data-video-duration />
             <output data-video-duration-label>${videoDur} s</output>
           </div>
           <p class="sheet-hint">Every clip is this long unless the request names a length. Longer clips take proportionally longer to render (about 5 minutes per 4 seconds at the default size). Over 10 seconds, consider Low-memory mode.</p>
           ${speedSettingHtml("video", cfg)}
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
    }`;
}

// Settings live on their own panel at the top of Models, one job at a time, instead of inside the model picker.
const SETTINGS_ROLES = ["diffusion", "music", "video", "main", "coding", "reasoning", "standby"];
const SETTINGS_ROLE_MAP = Object.freeze({
  diffusion: "diffusion", music: "music", video: "video",
  main: "main", coding: "coding", reasoning: "reasoning", standby: "standby",
});
function safeSettingsRole(role) {
  return Object.prototype.hasOwnProperty.call(SETTINGS_ROLE_MAP, role) ? SETTINGS_ROLE_MAP[role] : "diffusion";
}
const SETTINGS_LABELS = { diffusion: "Images", music: "Music", video: "Video", main: "Chat", coding: "Coding", reasoning: "Reasoning", standby: "Standby" };
const SETTINGS_BLURB = {
  diffusion: "Steps, guidance, size, seed and what to avoid.",
  music: "Song length, steps, tempo, key and vocals.",
  video: "Clip length, shape, frame rate and sound.",
  main: "Creativity, reply length and memory use.",
  coding: "Creativity, reply length and memory use.",
  reasoning: "Creativity, reply length and memory use.",
  standby: "Creativity, reply length and memory use.",
};

function settingsRole() {
  if (!modelsState.settingsRole) {
    let saved = "";
    try { saved = localStorage.getItem("pixelbro_settings_job") || ""; } catch (_) {}
    modelsState.settingsRole = safeSettingsRole(saved);
  }
  return safeSettingsRole(modelsState.settingsRole);
}

function renderSettingsPanel() {
  const tabs = document.getElementById("gen-settings-tabs");
  const body = document.getElementById("gen-settings-body");
  if (!tabs || !body || !currentSettings) return;
  const role = settingsRole();
  tabs.innerHTML = SETTINGS_ROLES.map((r) => {
    const on = r === role;
    return `<button type="button" class="gen-settings-tab${on ? " is-on" : ""}" role="tab" aria-selected="${on}" data-settings-role="${r}"><span aria-hidden="true">${roleMeta(r).icon}</span>${SETTINGS_LABELS[r]}</button>`;
  }).join("");
  body.innerHTML = settingsFormHtml(role, "gen-settings-status");
}

function settingsFormHtml(role, statusId) {
  const safeRole = safeSettingsRole(role);
  const safeStatusId = statusId === "role-sheet-status" ? "role-sheet-status" : "gen-settings-status";
  const cfg = (currentSettings.models || {})[safeRole] || {};
  const cli = !ADVANCED_FIELDS[safeRole] ? ((catalogData && catalogData.llama_cpp_cli_previews) || {})[safeRole] || "" : "";
  const entry = findCatalogEntry(cfg.model_id, safeRole);
  return `
    <div data-settings-scope="${escapeHtml(safeRole)}">
      <p class="gen-settings-using">Using <strong>${escapeHtml(entry ? entry.name : cfg.model_id || "no model")}</strong> <button type="button" class="link-btn" data-change-role="${escapeHtml(safeRole)}">Change model</button></p>
      ${lengthSettingsHtml(safeRole, cfg)}
      <div class="sheet-group-label">${safeRole === "music" || safeRole === "video" ? "More settings" : "Settings"}</div>
      <div class="sheet-form-grid">${advancedFields(safeRole).map((f) => advancedFieldHtml(f, cfg)).join("")}</div>
      ${cli ? `<details class="sheet-cli-wrap"><summary>Equivalent llama.cpp command</summary><div class="sheet-cli"><code>${escapeHtml(cli)}</code></div></details>` : ""}
      <div class="gen-settings-foot">
        <span class="sheet-status" id="${safeStatusId}" role="status" aria-live="polite"></span>
        <button type="button" class="btn-crimson" data-adv-save>Save ${escapeHtml(SETTINGS_LABELS[safeRole].toLowerCase())} settings</button>
      </div>
    </div>`;
}

function showSettingsFor(role) {
  const safeRole = safeSettingsRole(role);
  modelsState.settingsRole = safeRole;
  try { localStorage.setItem("pixelbro_settings_job", safeRole); } catch (_) {}
  renderSettingsPanel();
}

function renderRoleSheet(role, opts = {}) {
  const sheet = document.getElementById("role-sheet");
  const body = document.getElementById("role-sheet-body");
  if (!sheet || !body || !currentSettings || !catalogData) return;
  const safeRole = safeSettingsRole(role);
  const rm = roleMeta(safeRole);
  const cfg = (currentSettings.models || {})[safeRole] || {};
  const options = sheetOptions(safeRole);
  const scroll = opts.keepScroll ? body.scrollTop : 0;
  document.getElementById("role-sheet-eyebrow").textContent = `${rm.icon}  ${rm.name}`;
  if (modelsState.sheetMode === "settings") {
    document.getElementById("role-sheet-title").textContent = `${SETTINGS_LABELS[safeRole]} settings`;
    body.innerHTML = settingsFormHtml(safeRole, "role-sheet-status");
    body.scrollTop = scroll;
    return;
  }
  document.getElementById("role-sheet-title").textContent = "Choose a model";
  const suggested = options.filter((o) => o.group === "suggested");
  const downloaded = options.filter((o) => o.group === "downloaded");
  const isText = !["diffusion", "music", "video"].includes(safeRole);
  body.innerHTML = `
    <p class="sheet-intro">${escapeHtml(rm.job)}${safeRole === "standby" ? " Pick something smaller than the chat model so both fit in memory." : ""}</p>
    <div class="sheet-status" id="role-sheet-status" role="status" aria-live="polite">${escapeHtml(modelsState.sheetStatus || "")}</div>
    <div class="sheet-group-label">Suggested for the Mac</div>
    <div class="model-options">${suggested.map((o) => optionHtml(safeRole, o, cfg)).join("")}</div>
    ${downloaded.length ? `<div class="sheet-group-label">Also downloaded</div><div class="model-options">${downloaded.map((o) => optionHtml(safeRole, o, cfg)).join("")}</div>` : ""}
    ${
      safeRole !== "music" && safeRole !== "video"
        ? `<form class="sheet-custom" data-custom-form>
             <label class="sheet-group-label" for="role-custom-input">${isText ? "Use a model by name" : "Use a model by Hugging Face ID"}</label>
             <div class="sheet-custom-row">
               <input type="text" id="role-custom-input" class="form-input" placeholder="${isText ? "e.g. mistral:7b" : "e.g. stabilityai/sdxl-turbo"}" spellcheck="false" autocapitalize="off" />
               <button type="submit" class="btn-outline">Use</button>
             </div>
           </form>`
        : ""
    }
    <button type="button" class="sheet-settings-link" data-open-settings="${escapeHtml(safeRole)}">
      <span><strong>Settings for ${escapeHtml(rm.name.toLowerCase())}</strong><small>${escapeHtml(SETTINGS_BLURB[safeRole] || "")}</small></span>
      <span aria-hidden="true">→</span>
    </button>`;
  body.scrollTop = scroll;
}

function openRoleSheet(role, mode = "models") {
  const safeRole = safeSettingsRole(role);
  modelsState.sheetRole = safeRole;
  modelsState.sheetMode = mode === "settings" ? "settings" : "models";
  modelsState.sheetStatus = "";
  renderRoleSheet(safeRole);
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
  ["role-sheet-status", "gen-settings-status"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) {
      el.textContent = text;
      el.className = `sheet-status ${kind}`;
    }
  });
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
    const shown = modelsState.sheetStatus;
    setTimeout(() => {
      const el = document.getElementById("gen-settings-status");
      if (el && el.textContent === shown) el.textContent = "";
    }, 4000);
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

function readAdvanced(role, body) {
  const out = {};
  advancedFields(role).forEach((f) => {
    const el = body.querySelector(`[data-adv="${f.key}"]`);
    if (!el) return;
    if (f.type === "toggle") out[f.key] = el.checked;
    else if (f.type === "seed") out[f.key] = el.value.trim() === "" ? -1 : parseInt(el.value, 10);
    else if (f.type === "number" || f.number) out[f.key] = el.value === "" ? undefined : Number(el.value);
    else out[f.key] = f.type === "text" ? el.value.trim() : el.value;
  });
  Object.keys(out).forEach((k) => out[k] === undefined && delete out[k]);
  return out;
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

async function fetchDownloadStatus() {
  try {
    const r = await apiFetch("/api/v1/models/download/status");
    return r.ok ? await r.json() : null;
  } catch (e) {
    return null;
  }
}

// Follows a download running on the Mac until it finishes: its live progress stream, plus a status check every
// few seconds. On an iPhone the stream can stall without ever closing (the app goes to the background, the
// connection drops); the status check keeps "Downloading 0%" from staying on screen after the download is done.
// Returns "" on success, the error text on failure, or null when the download can no longer be followed.
async function followDownloadStream(response, modelId) {
  let final = null;
  let gone = false;
  let lastRender = 0;
  const apply = (st) => {
    modelsState.pulling = { kind: st.kind, id: st.model_id, pct: st.total ? Math.round((st.completed / st.total) * 100) : modelsState.pulling ? modelsState.pulling.pct : 0 };
    if (st.done) final = st;
    else setPullProgress(`Downloading ${st.model_id}: ${st.status || "downloading"}`, modelsState.pulling.pct);
    if (Date.now() - lastRender > 800) {
      lastRender = Date.now();
      renderModelsPage();
    }
  };
  const check = async () => {
    const st = await fetchDownloadStatus();
    if (!st) return;
    if (st.model_id !== modelId) gone = true; // the server restarted or moved on to another download
    else apply(st);
  };

  const reader = response && response.body ? response.body.getReader() : null;
  if (reader) {
    const watchdog = setInterval(async () => {
      await check();
      if (final || gone) reader.cancel().catch(() => {});
    }, 4000);
    const decoder = new TextDecoder();
    let buffered = "";
    try {
      while (!final && !gone) {
        const { done, value } = await reader.read();
        if (done) break;
        buffered += decoder.decode(value, { stream: true });
        const lines = buffered.split("\n");
        buffered = lines.pop();
        for (const line of lines) {
          if (!line.startsWith("data: ")) continue; // ": still working" keep-alives and blank lines
          let st;
          try {
            st = JSON.parse(line.slice(6).trim());
          } catch (e) {
            continue;
          }
          if (st.model_id) apply(st);
        }
      }
    } catch (e) {
      // A dropped connection is not a failed download: it keeps going on the Mac, so keep checking below.
    } finally {
      clearInterval(watchdog);
    }
  }
  while (!final && !gone) {
    await new Promise((resolve) => setTimeout(resolve, 3000));
    await check();
  }
  return final ? final.error || "" : null;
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
    result = await followDownloadStream(response, modelId);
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
    loadVerify();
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
    const response = await apiFetch("/api/v1/models/download/watch").catch(() => null);
    await finishDownload(st.model_id, await followDownloadStream(response && response.ok ? response : null, st.model_id));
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

/* ---------- Model checks, per device (backend/verify.py) ---------- */
const VERIFY_DEV_LABEL = { mac: "Mac", worker: "GPU helper", phone: "iPhone" };

// The newest result per job across the Macs and GPU helpers feeds the job cards' "Test passed/failed" chips
function applyVerify(v) {
  if (!v || !v.devices) return;
  modelsState.verify = v;
  modelsState.health = {};
  modelsState.healthDetail = {};
  modelsState.testing = new Set();
  v.devices.forEach((d) => d.checks.forEach((c) => {
    if (c.state) modelsState.testing.add(c.slot);
    const l = c.last;
    if (d.kind === "phone" || !l || l.status === "SKIP") return;
    const cur = modelsState.health[c.slot];
    if (!cur || l.at > cur.at) {
      modelsState.health[c.slot] = { ok: l.status === "PASS", model_id: c.model_id, provider: "", latency_ms: 0, at: l.at };
      modelsState.healthDetail[c.slot] = { raw_error: l.error || "", ai_explanation: "" };
    }
  }));
}

async function loadVerify() {
  if (!(sessionCtx.is_host || sessionCtx.can_access_admin)) return;
  const r = await apiFetch("/api/v1/verify");
  if (r.ok) { applyVerify(await r.json()); renderModelsPage(); }
}

function renderHealthList() {
  const container = document.getElementById("sanity-results-container");
  const badge = document.getElementById("models-health-badge");
  if (!container) return;
  const v = modelsState.verify;
  if (!v) { container.innerHTML = `<div class="installed-empty">Loading…</div>`; return; }
  let fail = 0, pass = 0;
  v.devices.forEach((d) => d.checks.forEach((c) => { if (c.last?.status === "FAIL") fail++; else if (c.last?.status === "PASS") pass++; }));
  if (badge) {
    badge.textContent = v.running ? "TESTING…" : fail ? `${fail} FAILED` : pass ? "ALL PASSED" : "NOT RUN YET";
    badge.classList.toggle("badge-ok", Boolean(pass && !fail && !v.running));
  }
  if (!v.devices.length) { container.innerHTML = `<div class="installed-empty">No devices run models yet.</div>`; return; }
  const ago = (t) => (t ? formatGalleryDate(t) : "");
  container.innerHTML = (v.running || v.queued ? `<div class="verify-bar"><span>${v.running ? `Testing ${escapeHtml(v.running.label)} on the ${escapeHtml(v.running.name)}…` : "Starting…"}${v.queued ? ` · ${v.queued} more waiting` : ""}</span><button type="button" class="btn-outline" data-verify-cancel>Stop</button></div>` : "") +
    v.devices.map((d) => `
      <div class="verify-device">
        <div class="verify-device-head">
          <span class="verify-device-name">${escapeHtml(d.name)}</span>
          <span class="state-chip state-info">${VERIFY_DEV_LABEL[d.kind] || d.kind}</span>
          ${!d.online ? `<span class="state-chip state-bad">Offline</span>` : d.busy ? `<span class="state-chip state-info">Busy</span>` : ""}
          ${d.checks.length ? `<button type="button" class="btn-outline verify-all" data-verify-device="${escapeHtml(d.id)}" ${d.online ? "" : "disabled"}>Test all</button>` : ""}
        </div>
        ${d.checks.length ? d.checks.map((c) => {
          const l = c.last;
          const dot = c.state ? "testing" : !l ? "" : l.status === "PASS" ? "ok" : l.status === "FAIL" ? "bad" : "";
          const meta = c.state === "running" ? "Testing now…" : c.state === "queued" ? "Waiting its turn"
            : !l ? "Not tested yet" : l.status === "PASS" ? `Working · ${escapeHtml(l.note || "passed")} · ${escapeHtml(ago(l.at))}`
            : `${l.status === "SKIP" ? "Skipped" : "Failed"} · ${escapeHtml(ago(l.at))}`;
          return `
            <div class="health-row ${l?.status === "FAIL" && !c.state ? "is-failed" : ""}">
              <span class="health-dot ${dot}"></span>
              <div class="health-main">
                <div class="health-name">${escapeHtml(c.label)} <span class="health-model">${escapeHtml(c.model_id)}</span></div>
                <div class="health-meta">${meta}</div>
                ${l && l.status !== "PASS" && l.error && !c.state ? `<pre class="health-error">${escapeHtml(l.error)}</pre>` : ""}
              </div>
              <button type="button" class="btn-outline" data-verify-device="${escapeHtml(d.id)}" data-verify-slot="${escapeHtml(c.slot)}" ${c.state || !d.online ? "disabled" : ""}>Test</button>
            </div>`;
        }).join("") : `<div class="installed-empty">This device isn't set to do any jobs.</div>`}
        ${d.kind === "phone" ? `<div class="health-meta">Only while the PixelBro app is open on it.</div>` : ""}
      </div>`).join("");
}

async function runVerify(device = "all", slots = null) {
  const r = await apiFetch("/api/v1/verify", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ device, slots }),
  });
  if (r.ok) { applyVerify(await r.json()); renderModelsPage(); }
}

window.runSanityCheck = async function (slots = null) {
  if (!(sessionCtx.is_host || sessionCtx.can_access_admin)) return;
  await runVerify("all", slots);
};

function renderSanityReport(report) {
  // Full-mode reports from the old sweep; per-device checks arrive as verify_update instead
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
    else if (t.dataset.settingsRole) showSettingsFor(t.dataset.settingsRole);
    else if (t.dataset.openSettings) openRoleSheet(t.dataset.openSettings, "settings");
    else if (t.dataset.testRole) runSanityCheck([t.dataset.testRole]);
    else if (t.dataset.verifyDevice) runVerify(t.dataset.verifyDevice, t.dataset.verifySlot ? [t.dataset.verifySlot] : null);
    else if (t.hasAttribute("data-verify-cancel")) apiFetch("/api/v1/verify/cancel", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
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
      const scope = t.closest("[data-settings-scope]");
      const role = scope.dataset.settingsScope;
      saveRole(role, readAdvanced(role, scope), `${SETTINGS_LABELS[role]} settings saved.`);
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
      const label = e.target.parentElement.querySelector("[data-video-duration-label]");
      if (label) label.textContent = `${e.target.value} s`;
    }
    if (e.target.matches("[data-music-duration]")) {
      const label = e.target.parentElement.querySelector("[data-music-duration-label]");
      if (label) label.textContent = formatDuration(parseInt(e.target.value, 10));
    }
  };
  const onChange = (e) => {
    if (e.target.matches("[data-video-duration]")) {
      const sec = parseInt(e.target.value, 10);
      saveRole("video", { duration_sec: sec }, `Videos default to ${sec} seconds.`);
    }
    if (e.target.matches("[data-speed]")) {
      const role = e.target.dataset.speed;
      saveRole(role, { speed: e.target.value }, `${e.target.value === "quick" ? "Quick" : "Detailed"} ${role === "music" ? "songs" : "videos"} by default.`);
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
  // Swipe-down-to-dismiss on phones: see initSheetSwipe
}

async function loadSanityLogs() {
  if (!(sessionCtx.is_host || sessionCtx.can_access_admin)) return;
  const r = await apiFetch("/api/v1/sanity-logs");
  if (!r.ok) return;
  const logs = await r.json();
  loadVerify();
  const mini = document.getElementById("recent-sanity-mini");
  if (!mini) return;
  if (logs.length === 0) {
    mini.textContent = "No health checks run yet.";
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
        <strong>${escapeHtml((ROLE_HUD_NAMES[l.slot] || l.slot).toUpperCase())}</strong> (${escapeHtml(l.model_id)})${l.device ? ` · ${escapeHtml(l.device.startsWith("phone:") ? "iPhone" : l.device)}` : ""}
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

/** The card other household members see for a profile (the server sends them only these fields). */
function limitedProfileCardHtml(p, extraClass = "") {
  return `
        <div class="panel-box profile-card-limited ${escapeHtml(extraClass)}" style="background:var(--bg-deep); margin-bottom:0;">
          <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
            <span style="display:inline-block; width:10px; height:10px; border-radius:50%; background:${safeColor(p.avatar_color) || "#4a8dff"};"></span>
            <strong style="font-size:14px; color:var(--text-primary);">${escapeHtml(p.display_name)}</strong>
            ${p.honorific ? `<span class="chip-badge" style="color:var(--amber-pin); border-color:var(--amber-pin);">Addresses As: "${escapeHtml(p.honorific)}"</span>` : ""}
          </div>
          ${p.role_relation ? `<div style="font-size:12px; color:var(--text-secondary); margin-top:6px;">Role: <b>${escapeHtml(p.role_relation)}</b></div>` : ""}
          <div style="margin-top:10px; padding:10px 14px; border-radius:var(--radius-md); background:var(--surface-1); font-size:13px; line-height:1.55; color:var(--text-primary);">
            ${p.public_summary ? escapeHtml(p.public_summary) : `<span style="color:var(--text-muted);">No summary yet.</span>`}
          </div>
        </div>`;
}

// Profiles whose "how others see me" preview is open, with the last data fetched for each
const publicPreviews = new Map();

function publicPreviewHtml(profileId) {
  const data = publicPreviews.get(profileId);
  if (!data) return "";
  if (data.loading) return `<div class="public-preview"><div class="public-preview-head">Loading…</div></div>`;
  if (data.error) return `<div class="public-preview"><div class="public-preview-head">${escapeHtml(data.error)}</div></div>`;
  const tone = data.in_shared_chats && data.in_shared_chats.humor_and_tone;
  const mine = profileId === (sessionCtx.profile_id || (sessionCtx.is_host ? "usr-host" : ""));
  const [you, your] = mine ? ["you", "your"] : ["them", "their"];
  return `
    <div class="public-preview">
      <div class="public-preview-head">👁 This is all other people see about ${you}</div>
      ${limitedProfileCardHtml(data.profile, "public-preview-card")}
      <div class="public-preview-note">
        Hidden from them: ${your} full dossier, response strategy, learned traits and anything from ${your} locked or private chats.
        ${tone ? `<br>In a chat with others, PixelBro keeps ${your} style in mind (“${escapeHtml(tone)}”) but never shows it to them.` : ""}
      </div>
    </div>`;
}

window.togglePublicPreview = async function (profileId) {
  if (publicPreviews.has(profileId)) {
    publicPreviews.delete(profileId);
    renderUserProfilesUI(userProfilesList);
    return;
  }
  publicPreviews.set(profileId, { loading: true });
  renderUserProfilesUI(userProfilesList);
  await refreshPublicPreview(profileId);
};

async function refreshPublicPreview(profileId) {
  let data;
  try {
    const r = await apiFetch(`/api/v1/profiles/${encodeURIComponent(profileId)}/public-view`);
    data = r.ok ? await r.json() : { error: "Couldn't load the preview." };
  } catch (e) {
    data = { error: "Couldn't load the preview." };
  }
  if (!publicPreviews.has(profileId)) return; // closed meanwhile
  publicPreviews.set(profileId, data);
  const slot = document.getElementById(`public-preview-${profileId}`);
  if (slot) slot.innerHTML = publicPreviewHtml(profileId);
}

// Fields written by hand are pinned (the server's dossier keeper leaves them alone) until handed back
let profileEditSnapshot = null;
const PIN_LABELS = { humor_and_tone: "humor & vibe", bio_summary: "dossier summary", response_directive: "response directive", learned_traits: "traits", public_summary: "what others see" };
async function loadProfilePins(profileId) {
  const row = document.getElementById("prof-pin-row");
  if (!row) return;
  row.hidden = true;
  try {
    const r = await apiFetch(`/api/v1/profiles/${encodeURIComponent(profileId)}/pins`);
    if (!r.ok) return;
    const pinned = (await r.json()).pinned || [];
    if (document.getElementById("prof-edit-id").value !== profileId) return;
    document.getElementById("prof-pin-list").textContent = pinned.length ? `Written by hand: ${pinned.map((f) => PIN_LABELS[f] || f).join(", ")}.` : "";
    row.hidden = !pinned.length;
    document.getElementById("btn-prof-unpin").onclick = async () => {
      if (!confirm("Let the server's dossier keeper update these fields from this person's chats again? Your text stays until it next updates them.")) return;
      const u = await apiFetch(`/api/v1/profiles/${encodeURIComponent(profileId)}/unpin`, { method: "POST" });
      if (u.ok) loadProfilePins(profileId);
    };
  } catch (_) {}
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
  profileEditSnapshot = JSON.parse(JSON.stringify(prof));  // what the form opened with (see the save below)
  document.getElementById("prof-form-heading").textContent = `EDIT USER PROFILE // ${prof.display_name.toUpperCase()}${
    isHost && prof.profile_id !== myProfileId ? " (HOST COMPUTER OVERRIDE)" : ""
  }`;
  document.getElementById("prof-name-input").value = prof.display_name || "";
  document.getElementById("prof-honorific-input").value = prof.honorific || "";
  document.getElementById("prof-role-input").value = prof.role_relation || "";
  document.getElementById("prof-humor-input").value = prof.humor_and_tone || "";
  document.getElementById("prof-directive-input").value = prof.response_directive || "";
  document.getElementById("prof-bio-input").value = prof.bio_summary || "";
  document.getElementById("prof-public-input").value = prof.public_summary || "";
  document.getElementById("prof-traits-input").value = (prof.learned_traits || []).join("\n");
  const colorIn = document.getElementById("prof-color-input");
  if (colorIn) {
    colorIn.value = prof.avatar_color || "#ff1737";
  }
  loadProfilePins(prof.profile_id);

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
    ...(editId ? { public_summary: document.getElementById("prof-public-input").value.trim() } : {}),
    avatar_color: colorIn ? colorIn.value.trim() : undefined,
  };

  if (editId && profileEditSnapshot && profileEditSnapshot.profile_id === editId) {
    // Only the fields changed in this form: one the server updated while it was open keeps the newer text
    const snap = profileEditSnapshot;
    const was = { display_name: snap.display_name || "", honorific: snap.honorific || "", role_relation: snap.role_relation || "",
      humor_and_tone: snap.humor_and_tone || "", response_directive: snap.response_directive || "", bio_summary: snap.bio_summary || "",
      learned_traits: snap.learned_traits || [], avatar_color: snap.avatar_color || "", public_summary: snap.public_summary || "" };
    for (const k of Object.keys(payload)) {
      const a = typeof payload[k] === "string" ? payload[k].trim() : payload[k];
      const b = typeof was[k] === "string" ? was[k].trim() : was[k];
      if (k in was && JSON.stringify(a) === JSON.stringify(b)) delete payload[k];
    }
  }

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
          <input type="checkbox" ${t.completed ? "checked" : ""} data-change-call="toggleTaskItem" data-arg="${Number(t.id)}" />
          <div>
            <div style="font-size:13px; color:var(--text-primary);">${escapeHtml(t.title)}</div>
            <div style="font-family:var(--font-mono); font-size:10px; color:var(--text-muted);">
              ${escapeHtml(t.category)} • Due: ${escapeHtml(t.due_date)}
            </div>
          </div>
        </div>
        <div style="display:flex; align-items:center; gap:6px;">
          <span class="priority-tag priority-${escapeHtml(t.priority)}">${escapeHtml(t.priority)}</span>
          <button class="btn-outline" style="padding:2px 6px; font-size:10px;" data-call="deleteTaskItem" data-arg="${Number(t.id)}">✕</button>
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
        <button class="btn-outline" style="padding:2px 6px; font-size:10px;" data-call="deleteMemoryItem" data-arg="${Number(m.id)}">✕</button>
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
  box.textContent = "Writing your briefing from your tasks and memories…";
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

/* ==================== APPEARANCE: THEME (SKIN) × MODE (AUTO / LIGHT / DARK) ==================== */
// 2026-11-27 glass redesign: eight themes (glass.css, <html data-skin>), each with a light and a dark version. Saved
// per device in localStorage (pixelbro_skin, pixelbro_theme = mode); the inline <head> script applies it before first
// paint. The names match the PixelBro phone app's themes.
const SKINS = [
  { id: "midnight", name: "Midnight", note: "Indigo night", a: "#4f46e5", b: "#0e7490", c: "#9333ea", acc: "#7c8cff", dark: "#070913", light: "#eef0fa" },
  { id: "graphite", name: "Graphite", note: "Neutral pro", a: "#52525b", b: "#27272a", c: "#1e40af", acc: "#0a84ff", dark: "#0a0a0c", light: "#f2f2f5" },
  { id: "aurora", name: "Aurora", note: "Teal & violet", a: "#10b981", b: "#6366f1", c: "#22d3ee", acc: "#2dd4bf", dark: "#05111a", light: "#edf8f5" },
  { id: "pixelbro", name: "PixelBro", note: "Brand red", a: "#ff4d6a", b: "#7c3aed", c: "#22d3ee", acc: "#ff4d6a", dark: "#0b0a18", light: "#f6f1fb" },
  { id: "ocean", name: "Ocean", note: "Deep blue", a: "#2563eb", b: "#0891b2", c: "#6366f1", acc: "#3b82f6", dark: "#050c1d", light: "#edf3fc" },
  { id: "sunset", name: "Sunset", note: "Warm amber", a: "#f97316", b: "#db2777", c: "#eab308", acc: "#fb7a3c", dark: "#140a0c", light: "#fcf2ec" },
  { id: "forest", name: "Forest", note: "Green & gold", a: "#16a34a", b: "#ca8a04", c: "#0d9488", acc: "#4ade80", dark: "#06120a", light: "#f0f6ee" },
  { id: "lavender", name: "Lavender", note: "Soft violet", a: "#a855f7", b: "#ec4899", c: "#60a5fa", acc: "#c084fc", dark: "#0f0a1b", light: "#f5f0fc" },
];
const SKIN_IDS = SKINS.map((k) => k.id);
const OLD_COLOR_TO_SKIN = { tech: "graphite", plant: "forest", ocean: "ocean", electric: "sunset", midnight: "midnight" };
const THEME_MODE_NAMES = { auto: "Auto", light: "Light", dark: "Dark" };
const MODE_ICONS = {
  auto: '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 3a9 9 0 0 1 0 18z" fill="currentColor" stroke="none"/></svg>',
  light: '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"/></svg>',
  dark: '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>',
};
const prefersLightQuery = window.matchMedia ? window.matchMedia("(prefers-color-scheme: light)") : null;

function getThemePreference() {
  let mode = "dark";
  let skin = "";
  try {
    mode = localStorage.getItem("pixelbro_theme") || "dark";
    skin = localStorage.getItem("pixelbro_skin") || OLD_COLOR_TO_SKIN[localStorage.getItem("pixelbro_color") || ""] || "";
  } catch (_) {}
  if (OLD_COLOR_TO_SKIN[mode]) {
    skin = skin || OLD_COLOR_TO_SKIN[mode];
    mode = "dark";
  }
  if (!THEME_MODE_NAMES[mode]) mode = "dark";
  if (!SKIN_IDS.includes(skin)) skin = "midnight";
  return { mode, skin };
}

function saveThemePreference(pref) {
  try {
    localStorage.setItem("pixelbro_theme", pref.mode);
    localStorage.setItem("pixelbro_skin", pref.skin);
    ["pixelbro_color", "pixelbro_glass"].forEach((k) => localStorage.removeItem(k));
  } catch (_) {}
}

function renderThemePickers() {
  const pref = getThemePreference();
  document.querySelectorAll("[data-skin-picker]").forEach((box) => {
    const cards = box.dataset.skinPicker === "card";
    const html = SKINS.map((k) => {
      const vars = `--a:${k.a};--b:${k.b};--c:${k.c};--acc:${k.acc};--bg:${resolvedScheme(pref.mode) === "light" ? k.light : k.dark}`;
      const on = k.id === pref.skin;
      return cards
        ? `<button type="button" class="skin-card${on ? " is-selected" : ""}" data-skin-choice="${k.id}" role="radio" aria-checked="${on}" style="${vars}">
             <span class="skin-preview${resolvedScheme(pref.mode) === "light" ? " is-light" : ""}" aria-hidden="true"></span>
             <span class="skin-card-name">${escapeHtml(k.name)} <small>${escapeHtml(k.note)}</small></span>
           </button>`
        : `<button type="button" class="skin-swatch${on ? " is-selected" : ""}" data-skin-choice="${k.id}" role="menuitemradio" aria-checked="${on}" title="${escapeHtml(k.name)}" style="${vars}">
             <span class="skin-dot" aria-hidden="true"></span><span>${escapeHtml(k.name)}</span>
           </button>`;
    }).join("");
    if (box.innerHTML !== html) box.innerHTML = html;
  });
  document.querySelectorAll("[data-mode-picker]").forEach((box) => {
    const html = Object.keys(THEME_MODE_NAMES).map((m) =>
      `<button type="button" class="${m === pref.mode ? "is-selected" : ""}" data-mode-choice="${m}" role="radio" aria-checked="${m === pref.mode}">${MODE_ICONS[m]}<span>${THEME_MODE_NAMES[m]}</span></button>`
    ).join("");
    if (box.innerHTML !== html) box.innerHTML = html;
  });
}

function resolvedScheme(mode) {
  return mode === "light" || (mode === "auto" && prefersLightQuery && prefersLightQuery.matches) ? "light" : "dark";
}

function applyThemePreference(pref = getThemePreference()) {
  const { mode, skin } = pref;
  const resolved = resolvedScheme(mode);
  const root = document.documentElement;
  const k = SKINS.find((x) => x.id === skin) || SKINS[0];
  root.setAttribute("data-theme", resolved);
  root.setAttribute("data-theme-pref", mode);
  root.setAttribute("data-skin", k.id);
  ["data-color", "data-glass", "data-scene"].forEach((a) => root.removeAttribute(a));
  root.style.backgroundColor = resolved === "light" ? k.light : k.dark;
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", resolved === "light" ? k.light : k.dark);
  const btn = document.getElementById("btn-theme-toggle");
  if (btn) btn.title = `Appearance: ${k.name}, ${THEME_MODE_NAMES[mode]}`;
  renderThemePickers();
  syncMotionScene("");
}

// Theme and mode buttons anywhere on the page (the toolbar menu and Settings > Appearance)
document.addEventListener("click", (e) => {
  const skinBtn = e.target.closest && e.target.closest("[data-skin-choice]");
  const modeBtn = e.target.closest && e.target.closest("[data-mode-choice]");
  if (!skinBtn && !modeBtn) return;
  const pref = getThemePreference();
  if (skinBtn) pref.skin = skinBtn.dataset.skinChoice;
  if (modeBtn) pref.mode = modeBtn.dataset.modeChoice;
  saveThemePreference(pref);
  applyThemePreference(pref);
});

/* ==================== MOTION SCENES (Motion material, per colour) ====================
   Tech: a photographic circuit board, painted once on a canvas (solder mask, raised copper, gold pads, SMD
   parts, a QFP chip with gull-wing leads), with electrical pulses running out along its traces.
   Plant: detailed, lit leaves (veins, fold shading, sheen) in three depths with bokeh behind, swaying.
   Ocean: a WebGL water shader: sand floor with dispersive caustics, light shafts and drifting particles.
   Light and dark mode get their own lighting. Movement stops under Reduce Motion. */
const SCENE_COLORS = ["tech", "plant", "ocean"];
const SVG_NS = "http://www.w3.org/2000/svg";
let motionSceneKey = "";
let motionSceneStop = null;

function syncMotionScene(color, force = false) {
  const kind = SCENE_COLORS.includes(color) ? color : "";
  const root = document.documentElement;
  if (kind) root.setAttribute("data-scene", kind);
  else root.removeAttribute("data-scene");
  let host = document.getElementById("motion-scene");
  const light = root.getAttribute("data-theme") === "light";
  const key = kind && `${kind}|${light ? "l" : "d"}|${Math.round(innerWidth / 60)}x${Math.round(innerHeight / 60)}`;
  if (!force && host && key === motionSceneKey) return;
  if (motionSceneStop) { motionSceneStop(); motionSceneStop = null; }
  motionSceneKey = key;
  if (!kind) {
    if (host) host.remove();
    return;
  }
  if (!host) {
    host = document.createElement("div");
    host.id = "motion-scene";
    host.setAttribute("aria-hidden", "true");
    document.body.insertBefore(host, document.body.firstChild);
  }
  host.className = `scene-${kind}`;
  host.innerHTML = "";
  const opts = { light, still: !!(window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches) };
  try {
    if (kind === "tech") buildCircuitScene(host, opts);
    else if (kind === "plant") buildLeafScene(host, opts);
    else motionSceneStop = buildOceanScene(host, opts);
  } catch (err) {
    console.warn("Motion scene failed", err); // the plain gradient behind it stays
  }
}

function svgEl(tag, attrs, parent) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  if (parent) parent.appendChild(el);
  return el;
}

// Seeded random numbers, so a scene looks the same on every load of the same screen size
function sceneRandom(seed) {
  let t = seed >>> 0;
  return () => {
    t += 0x6d2b79f5;
    let r = Math.imul(t ^ (t >>> 15), 1 | t);
    r ^= r + Math.imul(r ^ (r >>> 7), 61 | r);
    return ((r ^ (r >>> 14)) >>> 0) / 4294967296;
  };
}

// A full-viewport canvas at device resolution (capped, to keep memory sane on phones)
function sceneCanvas(host, w, h, cls, maxDpr = 2) {
  const dpr = Math.min(maxDpr, window.devicePixelRatio || 1);
  const c = document.createElement("canvas");
  c.width = Math.round(w * dpr);
  c.height = Math.round(h * dpr);
  c.style.width = `${w}px`;
  c.style.height = `${h}px`;
  if (cls) c.className = cls;
  host.appendChild(c);
  const ctx = c.getContext("2d");
  ctx.scale(dpr, dpr);
  return { c, ctx, dpr };
}

// Fine grain, laid over surfaces so they read as material rather than flat colour
function noisePattern(ctx, size, rnd, strength) {
  const n = document.createElement("canvas");
  n.width = n.height = size;
  const g = n.getContext("2d");
  const img = g.createImageData(size, size);
  for (let i = 0; i < img.data.length; i += 4) {
    const v = 128 + (rnd() - 0.5) * 255 * strength;
    img.data[i] = img.data[i + 1] = img.data[i + 2] = v;
    img.data[i + 3] = 255;
  }
  g.putImageData(img, 0, 0);
  return ctx.createPattern(n, "repeat");
}

/* ---------- Tech: circuit board ---------- */
function buildCircuitScene(host, { light, still }) {
  const W = Math.max(320, innerWidth), H = Math.max(480, innerHeight);
  const rnd = sceneRandom(W * 7 + H);
  const cx = Math.round(W / 2), cy = Math.round(H * 0.46);
  const s = Math.round(Math.max(130, Math.min(280, Math.min(W, H) * 0.26)));
  const pal = light
    ? { mask: "#f1f0ec", maskDeep: "#d9d8d2", copper: "#e2e1dc", copperHi: "rgba(255,255,255,0.9)", copperLo: "rgba(120,118,110,0.35)",
        silk: "rgba(28,28,32,0.78)", hole: "#2a2620" }
    : { mask: "#121214", maskDeep: "#060607", copper: "#1d1d21", copperHi: "rgba(255,255,255,0.10)", copperLo: "rgba(0,0,0,0.75)",
        silk: "rgba(236,236,240,0.72)", hole: "#020202" };
  const { ctx } = sceneCanvas(host, W, H, "circuit-board");

  // Board: solder mask with a broad soft light from the top left, plus grain
  ctx.fillStyle = pal.mask;
  ctx.fillRect(0, 0, W, H);
  const lightG = ctx.createRadialGradient(W * 0.3, H * 0.2, 0, W * 0.3, H * 0.2, Math.max(W, H) * 1.05);
  lightG.addColorStop(0, light ? "rgba(255,255,255,0.7)" : "rgba(255,255,255,0.05)");
  lightG.addColorStop(1, light ? "rgba(0,0,0,0.06)" : "rgba(0,0,0,0.55)");
  ctx.fillStyle = lightG;
  ctx.fillRect(0, 0, W, H);
  ctx.save();
  ctx.globalAlpha = light ? 0.05 : 0.07;
  ctx.globalCompositeOperation = "overlay";
  ctx.fillStyle = noisePattern(ctx, 160, rnd, 1);
  ctx.fillRect(0, 0, W, H);
  ctx.restore();

  const traces = []; // point lists, in drawing order
  const pads = [];   // exposed gold pads at trace ends
  const vias = [];
  const blocked = (x, y, m) => Math.abs(x - cx) < s / 2 + m && Math.abs(y - cy) < s / 2 + m;

  // Fan-out: every lead of the QFP routes out, with a 45° jog that grows with distance from the centre so
  // traces never cross, then runs straight to a pad, a via or off the board
  const pitch = s >= 200 ? 9 : 8;
  const pins = Math.floor((s - 26) / pitch);
  const leadLen = 9;
  for (let side = 0; side < 4; side++) {
    for (let i = 0; i < pins; i++) {
      const o = (i - (pins - 1) / 2) * pitch;
      const sign = Math.sign(o);
      const a = 16 + (i % 3) * 3;
      const b = Math.abs(o) * 0.9;
      const reach = 30 + rnd() * Math.max(W, H) * 0.5;
      const dir = side === 0 || side === 3 ? -1 : 1;
      let pts;
      if (side === 0 || side === 2) {
        const x0 = cx + o, y0 = cy + dir * (s / 2 + leadLen), y1 = y0 + dir * a, x2 = x0 + sign * b, y2 = y1 + dir * b;
        pts = [[x0, y0], [x0, y1], [x2, y2], [x2, Math.max(-20, Math.min(H + 20, y2 + dir * reach))]];
      } else {
        const y0 = cy + o, x0 = cx + dir * (s / 2 + leadLen), x1 = x0 + dir * a, y2 = y0 + sign * b, x2 = x1 + dir * b;
        pts = [[x0, y0], [x1, y0], [x2, y2], [Math.max(-20, Math.min(W + 20, x2 + dir * reach)), y2]];
      }
      traces.push({ pts, w: 2.2, fan: true });
      const [ex, ey] = pts[3];
      if (ex > 8 && ex < W - 8 && ey > 8 && ey < H - 8) (rnd() < 0.55 ? vias : pads).push([ex, ey]);
    }
  }

  // Background routing: orthogonal buses with 45° corners, vias at the ends
  const step = 12;
  const runs = Math.round((W * H) / 30000);
  for (let n = 0; n < runs; n++) {
    let x = Math.round((rnd() * W) / step) * step, y = Math.round((rnd() * H) / step) * step;
    if (blocked(x, y, s * 0.55)) continue;
    const lanes = rnd() < 0.35 ? 2 + Math.floor(rnd() * 4) : 1;
    let horiz = rnd() < 0.5;
    const plan = [];
    const segs = 2 + Math.floor(rnd() * 3);
    for (let k = 0; k < segs; k++) {
      plan.push({ len: step * (3 + Math.floor(rnd() * 12)) * (rnd() < 0.5 ? -1 : 1), horiz, turn: rnd() < 0.5 ? -1 : 1 });
      horiz = !horiz;
    }
    for (let l = 0; l < lanes; l++) {
      let px = x + (plan[0].horiz ? 0 : l * 7), py = y + (plan[0].horiz ? l * 7 : 0);
      const pts = [[px, py]];
      let ok = true;
      for (const seg of plan) {
        if (seg.horiz) px += seg.len; else py += seg.len;
        pts.push([px, py]);
        if (blocked(px, py, 30)) { ok = false; break; }
      }
      if (!ok || pts.length < 2) continue;
      // 45° corners: cut each inner corner by 6px
      const smooth = [pts[0]];
      for (let k = 1; k < pts.length - 1; k++) {
        const [ax, ay] = pts[k - 1], [bx, by] = pts[k], [qx, qy] = pts[k + 1];
        const c = 6;
        smooth.push([bx - Math.sign(bx - ax) * c, by - Math.sign(by - ay) * c], [bx + Math.sign(qx - bx) * c, by + Math.sign(qy - by) * c]);
      }
      smooth.push(pts[pts.length - 1]);
      traces.push({ pts: smooth, w: lanes > 1 ? 1.5 : 1.8 + (rnd() < 0.2 ? 2 : 0) });
      vias.push(smooth[0], smooth[smooth.length - 1]);
    }
  }
  for (let n = 0; n < (W * H) / 9000; n++) {
    const x = rnd() * W, y = rnd() * H;
    if (!blocked(x, y, 40)) vias.push([x, y]);
  }

  // Copper under the mask: a slightly raised ridge, lit from the top left
  const strokePath = (pts) => {
    ctx.beginPath();
    ctx.moveTo(pts[0][0], pts[0][1]);
    for (let k = 1; k < pts.length; k++) ctx.lineTo(pts[k][0], pts[k][1]);
    ctx.stroke();
  };
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  for (const [dx, dy, col, extra] of [[0.8, 0.9, pal.copperLo, 0.6], [-0.5, -0.6, pal.copperHi, 0], [0, 0, pal.copper, 0]]) {
    ctx.strokeStyle = col;
    ctx.save();
    ctx.translate(dx, dy);
    for (const t of traces) { ctx.lineWidth = t.w + extra; strokePath(t.pts); }
    ctx.restore();
  }

  const gold = (x, y, r) => {
    const g = ctx.createRadialGradient(x - r * 0.4, y - r * 0.5, r * 0.1, x, y, r * 1.2);
    g.addColorStop(0, "#fff3c4");
    g.addColorStop(0.35, "#e9c46a");
    g.addColorStop(1, "#a87a2a");
    return g;
  };
  // Vias: plated ring through a tented hole
  for (const [x, y] of vias) {
    ctx.fillStyle = pal.copperLo;
    ctx.beginPath(); ctx.arc(x + 0.6, y + 0.8, 3.3, 0, 7); ctx.fill();
    ctx.fillStyle = gold(x, y, 3);
    ctx.beginPath(); ctx.arc(x, y, 3, 0, 7); ctx.fill();
    ctx.fillStyle = pal.hole;
    ctx.beginPath(); ctx.arc(x, y, 1.25, 0, 7); ctx.fill();
  }
  // Test pads: exposed ENIG gold
  for (const [x, y] of pads) {
    ctx.fillStyle = pal.copperLo;
    ctx.beginPath(); ctx.arc(x + 0.7, y + 0.9, 4.6, 0, 7); ctx.fill();
    ctx.fillStyle = gold(x, y, 4.4);
    ctx.beginPath(); ctx.arc(x, y, 4.4, 0, 7); ctx.fill();
  }

  // SMD parts: resistors (black, white value code) and capacitors (tan), tinned ends, soft shadow
  const silkText = (txt, x, y, size = 7) => {
    ctx.fillStyle = pal.silk;
    ctx.font = `600 ${size}px ui-monospace, Menlo, monospace`;
    ctx.fillText(txt, x, y);
  };
  const part = (x, y, vertical, kind, label) => {
    const L = kind === "big" ? 22 : 15, Wd = kind === "big" ? 11 : 8;
    ctx.save();
    ctx.translate(x, y);
    if (vertical) ctx.rotate(Math.PI / 2);
    ctx.shadowColor = light ? "rgba(0,0,0,0.25)" : "rgba(0,0,0,0.8)";
    ctx.shadowBlur = 4; ctx.shadowOffsetX = 1.5; ctx.shadowOffsetY = 2;
    const body = ctx.createLinearGradient(0, -Wd / 2, 0, Wd / 2);
    if (kind === "res") { body.addColorStop(0, "#3a3a3e"); body.addColorStop(0.4, "#151517"); body.addColorStop(1, "#0a0a0b"); }
    else { body.addColorStop(0, "#d8b98a"); body.addColorStop(0.45, "#a9875a"); body.addColorStop(1, "#7a5d3a"); }
    ctx.fillStyle = body;
    ctx.fillRect(-L / 2, -Wd / 2, L, Wd);
    ctx.shadowColor = "transparent";
    const end = ctx.createLinearGradient(0, -Wd / 2, 0, Wd / 2);
    end.addColorStop(0, "#f4f5f7"); end.addColorStop(0.5, "#a9adb5"); end.addColorStop(1, "#6d717a");
    ctx.fillStyle = end;
    ctx.fillRect(-L / 2 - 1, -Wd / 2 - 0.5, L * 0.24, Wd + 1);
    ctx.fillRect(L / 2 + 1 - L * 0.24, -Wd / 2 - 0.5, L * 0.24, Wd + 1);
    if (kind === "res") {
      ctx.fillStyle = "rgba(240,240,240,0.85)";
      ctx.font = "600 4.5px ui-monospace, Menlo, monospace";
      ctx.textAlign = "center"; ctx.textBaseline = "middle";
      ctx.fillText(String(100 + Math.floor(rnd() * 900)), 0, 0.3);
    }
    ctx.restore();
    // Silkscreen outline and reference designator
    ctx.strokeStyle = pal.silk; ctx.lineWidth = 0.8;
    const hw = (vertical ? Wd : L) / 2 + 3, hh = (vertical ? L : Wd) / 2 + 3;
    ctx.strokeRect(x - hw, y - hh, hw * 2, hh * 2);
    silkText(label, x - hw, y - hh - 3, 6);
  };
  let rn = 1, cn = 1;
  const nParts = Math.round((W * H) / 22000);
  for (let n = 0; n < nParts; n++) {
    const x = rnd() * W, y = rnd() * H;
    if (blocked(x, y, 70)) continue;
    const kind = rnd() < 0.5 ? "res" : rnd() < 0.8 ? "cap" : "big";
    part(x, y, rnd() < 0.5, kind, kind === "res" ? `R${rn++}` : `C${cn++}`);
  }
  // Decoupling caps hugging the chip
  for (let k = 0; k < 4; k++) {
    const off = s / 2 + 34;
    const corners = [[-1, -1], [1, -1], [1, 1], [-1, 1]][k];
    part(cx + corners[0] * off, cy + corners[1] * off, k % 2 === 0, "cap", `C${cn++}`);
  }
  // Fiducials and board markings
  for (const [fx, fy] of [[22, 22], [W - 22, H - 22], [W - 22, 22]]) {
    ctx.fillStyle = light ? "rgba(0,0,0,0.06)" : "rgba(255,255,255,0.04)";
    ctx.beginPath(); ctx.arc(fx, fy, 7, 0, 7); ctx.fill();
    ctx.fillStyle = gold(fx, fy, 3.5);
    ctx.beginPath(); ctx.arc(fx, fy, 3.5, 0, 7); ctx.fill();
  }
  silkText("PIXELBRO  MAINBOARD  REV 2.6", 36, H - 18, 8);
  silkText("94V-0  E482917", W - 140, H - 18, 7);

  // The chip: QFP package with tinned gull-wing leads soldered to pads
  const half = s / 2;
  for (let side = 0; side < 4; side++) {
    for (let i = 0; i < pins; i++) {
      const o = (i - (pins - 1) / 2) * pitch;
      ctx.save();
      ctx.translate(cx, cy);
      ctx.rotate((side * Math.PI) / 2);
      // side 0 is the top edge after rotation: lead runs from the body edge up to its pad
      ctx.fillStyle = gold(o, -half - 6, 4);
      ctx.fillRect(o - 2.4, -half - leadLen - 2, 4.8, leadLen + 2); // pad / solder
      const lead = ctx.createLinearGradient(o - 1.6, 0, o + 1.6, 0);
      lead.addColorStop(0, "#7e838c"); lead.addColorStop(0.45, "#f2f4f7"); lead.addColorStop(1, "#8a8f98");
      ctx.fillStyle = lead;
      ctx.fillRect(o - 1.6, -half - leadLen + 1, 3.2, leadLen - 1);
      ctx.fillStyle = "rgba(0,0,0,0.35)";
      ctx.fillRect(o - 1.6, -half - 3, 3.2, 1.2); // knee of the gull wing
      ctx.restore();
    }
  }
  ctx.save();
  ctx.shadowColor = "rgba(0,0,0,0.6)";
  ctx.shadowBlur = 18; ctx.shadowOffsetX = 4; ctx.shadowOffsetY = 7;
  const body = ctx.createLinearGradient(cx - half, cy - half, cx + half, cy + half);
  body.addColorStop(0, "#2a2a2f"); body.addColorStop(0.5, "#141417"); body.addColorStop(1, "#0b0b0d");
  ctx.fillStyle = body;
  ctx.fillRect(cx - half, cy - half, s, s);
  ctx.restore();
  // Bevel and moulded surface
  ctx.strokeStyle = "rgba(255,255,255,0.12)"; ctx.lineWidth = 1.2;
  ctx.strokeRect(cx - half + 3, cy - half + 3, s - 6, s - 6);
  ctx.save();
  ctx.beginPath(); ctx.rect(cx - half, cy - half, s, s); ctx.clip();
  ctx.globalAlpha = 0.09;
  ctx.globalCompositeOperation = "overlay";
  ctx.fillStyle = noisePattern(ctx, 96, rnd, 1);
  ctx.fillRect(cx - half, cy - half, s, s);
  ctx.globalCompositeOperation = "source-over";
  ctx.globalAlpha = 1;
  const sheen = ctx.createLinearGradient(cx - half, cy - half, cx + half * 0.2, cy + half * 0.4);
  sheen.addColorStop(0, "rgba(255,255,255,0.10)"); sheen.addColorStop(1, "rgba(255,255,255,0)");
  ctx.fillStyle = sheen;
  ctx.fillRect(cx - half, cy - half, s, s);
  ctx.restore();
  // Pin 1 dimple, ejector marks and laser marking
  const dimple = (x, y, r, a) => {
    const g = ctx.createRadialGradient(x + r * 0.3, y + r * 0.3, 0, x, y, r);
    g.addColorStop(0, `rgba(255,255,255,${a})`); g.addColorStop(1, "rgba(0,0,0,0.5)");
    ctx.fillStyle = g; ctx.beginPath(); ctx.arc(x, y, r, 0, 7); ctx.fill();
  };
  dimple(cx - half + 14, cy - half + 14, 5, 0.14);
  dimple(cx + half - 16, cy + half - 16, 9, 0.05);
  ctx.textAlign = "center"; ctx.textBaseline = "middle";
  ctx.fillStyle = "rgba(205,205,212,0.55)";
  ctx.font = `700 ${Math.round(s * 0.11)}px ui-sans-serif, -apple-system, Helvetica, sans-serif`;
  ctx.fillText("PIXELBRO", cx, cy - s * 0.08);
  ctx.fillStyle = "rgba(205,205,212,0.38)";
  ctx.font = `500 ${Math.round(s * 0.058)}px ui-monospace, Menlo, monospace`;
  ctx.fillText("PB-9000  NEURAL", cx, cy + s * 0.06);
  ctx.fillText("2646  A1  TW", cx, cy + s * 0.15);
  ctx.textAlign = "start"; ctx.textBaseline = "alphabetic";
  silkText("U1", cx - half - 4, cy - half - leadLen - 8, 9);

  // A status LED beside the chip, blinking
  const led = document.createElement("div");
  led.className = "c-led";
  led.style.left = `${cx + half + 30}px`;
  led.style.top = `${cy - half - 22}px`;
  host.appendChild(led);
  part(cx + half + 30, cy - half - 22, false, "res", "D1");

  // A slow glossy reflection sweeping over the board
  const gloss = document.createElement("div");
  gloss.className = "c-gloss";
  host.appendChild(gloss);

  // Pulses: a white-hot core in a red glow, running out from the chip along its traces
  const svg = svgEl("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, class: "circuit-pulses" }, host);
  const fan = traces.filter((t) => t.fan);
  const others = traces.filter((t) => !t.fan);
  const pick = [];
  const want = Math.min(fan.length, Math.max(14, Math.round((W * H) / 40000)));
  for (let k = 0; k < want; k++) pick.push(fan[Math.floor(rnd() * fan.length)]);
  for (let k = 0; k < Math.min(others.length, 8); k++) pick.push(others[Math.floor(rnd() * others.length)]);
  for (const t of new Set(pick)) {
    const d = `M${t.pts.map((p) => p.join(" ")).join("L")}`;
    const dur = (2.6 + rnd() * 4).toFixed(2), delay = (-rnd() * 8).toFixed(2);
    for (const cls of ["c-pulse-glow", "c-pulse", "c-pulse-core"]) {
      const p = svgEl("path", { d, pathLength: 100, class: cls }, svg);
      p.style.animationDuration = `${dur}s`;
      p.style.animationDelay = `${delay}s`;
    }
  }
  if (still) svg.style.display = "none";
}

/* ---------- Plant: leaves ---------- */
// One leaf on its own canvas, stem at the bottom centre, tip at the top. Painted like a photo: per-leaf colour,
// light glowing through toward the tip, a fold along the midrib, soft darker margins, mottling, pinnate veins
// that sweep toward the tip, and a waxy specular highlight.
function paintLeaf(kind, w, h, rnd, light, depth) {
  const dpr = Math.min(1.75, window.devicePixelRatio || 1);
  const c = document.createElement("canvas");
  c.width = Math.round(w * dpr);
  c.height = Math.round(h * dpr);
  const ctx = c.getContext("2d");
  ctx.scale(dpr, dpr);
  const mx = w / 2, base = h - 2, tip = 2;
  const len = base - tip;
  const lean = (rnd() - 0.5) * w * 0.16;
  const stemFrac = 0.1;
  const rib = (t) => [mx + lean * Math.sin(t * Math.PI * 0.9), base - t * len]; // t: 0 stem end → 1 tip
  const T = (u) => stemFrac + u * (1 - stemFrac); // u: 0 blade base → 1 tip
  const widthAt = (u) => {
    if (kind === "lance") return w * 0.47 * Math.pow(Math.sin(Math.PI * Math.pow(u, 0.75)), 1.15);
    if (kind === "elliptic") return w * 0.48 * Math.pow(Math.sin(Math.PI * Math.pow(u, 0.9)), 0.75);
    return w * 0.48 * Math.pow(Math.sin(Math.PI * Math.pow(u, 0.62)), 0.85); // ovate: broad near the base
  };
  const edge = (u, side) => { const [x, y] = rib(T(u)); return [x + side * widthAt(u), y]; };
  const bladePath = () => {
    ctx.beginPath();
    for (let i = 0; i <= 80; i++) { const [x, y] = edge(i / 80, -1); i ? ctx.lineTo(x, y) : ctx.moveTo(x, y); }
    for (let i = 80; i >= 0; i--) { const [x, y] = edge(i / 80, 1); ctx.lineTo(x, y); }
    ctx.closePath();
  };

  const hue = 98 + rnd() * 26;
  const sat = (light ? 48 : 38) + rnd() * 18;
  const lit = (light ? [36, 33, 31] : [9, 13, 17])[depth] + (rnd() - 0.5) * 6;
  const hsl = (dh, ds, dl, a = 1) => `hsla(${hue + dh}, ${Math.min(95, sat + ds)}%, ${Math.max(2, lit + dl)}%, ${a})`;

  // Stem
  ctx.strokeStyle = hsl(-6, -8, -2);
  ctx.lineWidth = Math.max(1.6, w * 0.03);
  ctx.lineCap = "round";
  ctx.beginPath();
  ctx.moveTo(mx, h);
  const [sx, sy] = rib(stemFrac);
  ctx.quadraticCurveTo(mx, (h + sy) / 2, sx, sy);
  ctx.stroke();

  ctx.save();
  bladePath();
  ctx.clip();
  // Body: deeper at the base, glowing yellow-green toward the tip where light passes through
  const g = ctx.createLinearGradient(0, base, 0, tip);
  g.addColorStop(0, hsl(0, 0, -2));
  g.addColorStop(0.5, hsl(-3, 6, light ? 8 : 5));
  g.addColorStop(1, hsl(-12, 12, light ? 20 : 12));
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, w, h);
  // Large-scale mottling, so no two patches of the blade are quite the same tone
  const blot = document.createElement("canvas");
  blot.width = 10; blot.height = 16;
  const bg = blot.getContext("2d");
  for (let y = 0; y < 16; y++) for (let x = 0; x < 10; x++) {
    const v = Math.round(rnd() * 255);
    bg.fillStyle = `rgb(${v},${v},${v})`;
    bg.fillRect(x, y, 1, 1);
  }
  ctx.globalCompositeOperation = "overlay";
  ctx.globalAlpha = 0.16;
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(blot, 0, 0, w, h);
  ctx.globalAlpha = 0.05;
  ctx.fillStyle = noisePattern(ctx, 64, rnd, 1);
  ctx.fillRect(0, 0, w, h);
  ctx.globalAlpha = 1;
  ctx.globalCompositeOperation = "source-over";
  // Fold: two gently curved halves, the right one turned away from the light
  const fold = ctx.createLinearGradient(mx - w * 0.5, 0, mx + w * 0.5, 0);
  fold.addColorStop(0, "rgba(0,0,0,0.10)");
  fold.addColorStop(0.3, "rgba(255,255,255,0.05)");
  fold.addColorStop(0.49, "rgba(255,255,255,0.10)");
  fold.addColorStop(0.51, "rgba(0,0,0,0.10)");
  fold.addColorStop(0.75, "rgba(0,0,0,0.14)");
  fold.addColorStop(1, "rgba(0,0,0,0.30)");
  ctx.fillStyle = fold;
  ctx.fillRect(0, 0, w, h);
  // Soft darker margins
  ctx.filter = `blur(${Math.max(2, w * 0.05).toFixed(1)}px)`;
  ctx.strokeStyle = "rgba(0,0,0,0.22)";
  ctx.lineWidth = w * 0.12;
  bladePath();
  ctx.stroke();
  ctx.filter = "none";

  // Pinnate veins: leave the midrib at an acute angle and sweep toward the tip, fading near the margin
  const nV = kind === "lance" ? 14 : kind === "elliptic" ? 8 : 11;
  const vw = Math.max(0.6, w / 140);
  for (const side of [-1, 1]) {
    for (let k = 0; k < nV; k++) {
      const u0 = 0.06 + ((k + 0.5 + (rnd() - 0.5) * 0.5) / nV) * 0.82;
      const du = (kind === "lance" ? 0.12 : kind === "elliptic" ? 0.2 : 0.15) * (0.85 + rnd() * 0.3);
      const u1 = Math.min(0.98, u0 + du);
      const [x0, y0] = rib(T(u0));
      const [cx1, cy1] = rib(T(u0 + du * 0.35));
      const [ex, ey] = edge(u1, side * 0.9);
      const qx = cx1 + side * widthAt(u0) * 0.5, qy = cy1;
      const vg = ctx.createLinearGradient(x0, y0, ex, ey);
      vg.addColorStop(0, hsl(-8, -10, light ? 26 : 12, light ? 0.55 : 0.4));
      vg.addColorStop(1, hsl(-8, -10, light ? 26 : 12, 0));
      for (const [col, off, lw] of [["rgba(0,0,0,0.16)", 0.8, 1.6], [vg, 0, 1]]) {
        ctx.strokeStyle = col;
        ctx.lineWidth = lw * vw * (1.3 - u0 * 0.6);
        ctx.beginPath();
        ctx.moveTo(x0 + off, y0 + off);
        ctx.quadraticCurveTo(qx + off, qy + off, ex + off, ey + off);
        ctx.stroke();
      }
    }
  }
  // Midrib: a tapering raised ridge
  const ribPoly = (dx, widthMul) => {
    ctx.beginPath();
    for (let i = 0; i <= 50; i++) {
      const u = i / 50, [x, y] = rib(T(u * 0.97));
      const r = Math.max(0.3, w * 0.016 * widthMul * (1 - u));
      i ? ctx.lineTo(x - r + dx, y) : ctx.moveTo(x - r + dx, y);
    }
    for (let i = 50; i >= 0; i--) {
      const u = i / 50, [x, y] = rib(T(u * 0.97));
      ctx.lineTo(x + Math.max(0.3, w * 0.016 * widthMul * (1 - u)) + dx, y);
    }
    ctx.fill();
  };
  ctx.fillStyle = "rgba(0,0,0,0.2)";
  ribPoly(1.2, 1.2);
  ctx.fillStyle = hsl(-10, -12, light ? 30 : 16, light ? 0.75 : 0.6);
  ribPoly(0, 1);

  // Waxy specular highlight on the lit half, soft, plus a tighter hotspot
  const spec = (u, off, rx, ry, a, blur) => {
    const [x, y] = rib(T(u));
    ctx.save();
    ctx.filter = `blur(${blur.toFixed(1)}px)`;
    ctx.translate(x - off, y);
    ctx.rotate(-0.12);
    const sg = ctx.createRadialGradient(0, 0, 0, 0, 0, ry);
    sg.addColorStop(0, `rgba(255,255,245,${a})`);
    sg.addColorStop(1, "rgba(255,255,245,0)");
    ctx.scale(rx / ry, 1);
    ctx.fillStyle = sg;
    ctx.beginPath(); ctx.arc(0, 0, ry, 0, 7); ctx.fill();
    ctx.restore();
  };
  const glossy = kind === "ovate" ? 1 : 0.7;
  spec(0.5, w * 0.2, w * 0.13, len * 0.3, (light ? 0.34 : 0.13) * glossy, w * 0.02);
  spec(0.42, w * 0.18, w * 0.05, len * 0.1, (light ? 0.38 : 0.16) * glossy, w * 0.012);
  ctx.restore();

  // A fine lit rim along the margin
  ctx.save();
  ctx.globalCompositeOperation = "source-atop";
  ctx.strokeStyle = hsl(-14, 10, light ? 34 : 18, 0.5);
  ctx.lineWidth = 1;
  bladePath();
  ctx.stroke();
  ctx.restore();
  return c;
}

function buildLeafScene(host, { light, still }) {
  const W = Math.max(320, innerWidth), H = Math.max(480, innerHeight);
  const rnd = sceneRandom(W * 3 + H * 11);
  const m = Math.min(W, H), M = Math.max(W, H);

  // Far canopy: out-of-focus foliage and sun bokeh, painted once and blurred
  const { ctx } = sceneCanvas(host, W, H, "leaf-far", 1);
  const sky = ctx.createLinearGradient(0, 0, 0, H);
  if (light) { sky.addColorStop(0, "#eaf6d8"); sky.addColorStop(0.5, "#c7e2a8"); sky.addColorStop(1, "#9cc77e"); }
  else { sky.addColorStop(0, "#0c2214"); sky.addColorStop(0.6, "#07160c"); sky.addColorStop(1, "#040c07"); }
  ctx.fillStyle = sky;
  ctx.fillRect(0, 0, W, H);
  ctx.filter = `blur(${Math.round(m * 0.03)}px)`;
  for (let k = 0; k < 40; k++) {
    const x = rnd() * W, y = rnd() * H, r = m * (0.06 + rnd() * 0.16);
    ctx.fillStyle = light
      ? `hsla(${95 + rnd() * 30}, ${35 + rnd() * 25}%, ${38 + rnd() * 22}%, 0.55)`
      : `hsla(${110 + rnd() * 30}, ${40 + rnd() * 20}%, ${6 + rnd() * 10}%, 0.8)`;
    ctx.beginPath();
    ctx.ellipse(x, y, r, r * (0.4 + rnd() * 0.5), rnd() * 3, 0, 7);
    ctx.fill();
  }
  ctx.filter = `blur(${Math.round(m * 0.006)}px)`;
  ctx.globalCompositeOperation = light ? "screen" : "lighter";
  for (let k = 0; k < 34; k++) {
    const x = rnd() * W, y = rnd() * H * 0.75, r = m * (0.01 + rnd() * 0.035);
    const a = light ? 0.35 + rnd() * 0.4 : 0.05 + rnd() * 0.1;
    const g = ctx.createRadialGradient(x, y, 0, x, y, r);
    g.addColorStop(0, `rgba(255,248,210,${a})`);
    g.addColorStop(0.75, `rgba(255,240,190,${a * 0.8})`);
    g.addColorStop(1, "rgba(255,240,190,0)");
    ctx.fillStyle = g;
    ctx.beginPath(); ctx.arc(x, y, r, 0, 7); ctx.fill();
  }
  ctx.globalCompositeOperation = "source-over";
  ctx.filter = "none";

  // Leaves come in from the edges, stems off screen, pointing inward
  const kinds = ["ovate", "lance", "elliptic"];
  const layers = [
    { n: Math.round(6 + W / 300), size: [0.28, 0.42], blur: Math.max(2, m * 0.006), inset: 0.25 },
    { n: Math.round(5 + W / 360), size: [0.36, 0.55], blur: 0, inset: 0.12 },
    { n: Math.round(3 + W / 520), size: [0.5, 0.75], blur: 0, inset: 0.02 },
  ];
  layers.forEach((layer, depth) => {
    for (let i = 0; i < layer.n; i++) {
      const kind = depth === 0 ? kinds[Math.floor(rnd() * 3)] : kinds[(i + depth) % 3];
      const lh = Math.round(Math.min(M * 0.6, m * (layer.size[0] + rnd() * (layer.size[1] - layer.size[0]))));
      const lw = Math.round(lh * (kind === "lance" ? 0.3 : kind === "elliptic" ? 0.44 : 0.56));
      // Anchor on a random edge, slightly outside it, leaf pointing toward the centre (with some spread)
      const edge = Math.floor(rnd() * 4);
      const u = rnd();
      const ax = edge === 0 ? u * W : edge === 1 ? W + lh * 0.08 : edge === 2 ? u * W : -lh * 0.08;
      const ay = edge === 0 ? -lh * 0.08 : edge === 1 ? u * H : edge === 2 ? H + lh * 0.08 : u * H;
      const toward = Math.atan2(H * 0.46 - ay, W / 2 - ax) * (180 / Math.PI) + 90 + (rnd() - 0.5) * 70;
      const el = document.createElement("div");
      el.className = `leaf leaf-d${depth}`;
      el.style.width = `${lw}px`;
      el.style.height = `${lh}px`;
      // Pull the anchor inward so part of the blade shows
      const rad = ((toward - 90) * Math.PI) / 180;
      const pull = lh * layer.inset;
      el.style.left = `${ax + Math.cos(rad) * pull - lw / 2}px`;
      el.style.top = `${ay + Math.sin(rad) * pull - lh}px`;
      el.style.setProperty("--r", `${toward.toFixed(1)}deg`);
      el.style.setProperty("--s", `${((rnd() < 0.5 ? -1 : 1) * (1.2 + rnd() * (depth === 2 ? 2 : 3))).toFixed(2)}deg`);
      el.style.animationDuration = `${(5 + rnd() * 6).toFixed(1)}s`;
      el.style.animationDelay = `${(-rnd() * 10).toFixed(1)}s`;
      const leaf = paintLeaf(kind, lw, lh, rnd, light, depth);
      if (layer.blur) leaf.style.filter = `blur(${layer.blur.toFixed(1)}px)`;
      el.appendChild(leaf);
      host.appendChild(el);
    }
  });

  // Sunlight drifting through the canopy
  for (let i = 0; i < 2; i++) {
    const sun = document.createElement("div");
    sun.className = "leaf-sun";
    sun.style.left = `${15 + rnd() * 70}%`;
    sun.style.top = `${10 + rnd() * 50}%`;
    sun.style.animationDuration = `${18 + rnd() * 14}s`;
    host.appendChild(sun);
  }
  if (still) host.classList.add("is-still");
}

/* ---------- Ocean: WebGL water ---------- */
const OCEAN_FRAG = `
precision highp float;
uniform vec2 uRes;
uniform float uTime;
uniform float uLight;
varying vec2 vUv;

vec2 hash2(vec2 p) {
  p = vec2(dot(p, vec2(127.1, 311.7)), dot(p, vec2(269.5, 183.3)));
  return fract(sin(p) * 43758.5453);
}
float hash1(vec2 p) { return fract(sin(dot(p, vec2(41.3, 289.1))) * 45758.5453); }
float vnoise(vec2 p) {
  vec2 i = floor(p), f = fract(p);
  f = f * f * (3.0 - 2.0 * f);
  return mix(mix(hash1(i), hash1(i + vec2(1.0, 0.0)), f.x), mix(hash1(i + vec2(0.0, 1.0)), hash1(i + vec2(1.0, 1.0)), f.x), f.y);
}
float fbm(vec2 p) {
  float v = 0.0, a = 0.5;
  for (int i = 0; i < 4; i++) { v += a * vnoise(p); p = p * 2.03 + 17.1; a *= 0.5; }
  return v;
}
// Distance to the nearest Voronoi cell edge, with drifting cell centres: bright thin lines = caustic web
float cellEdge(vec2 p, float t) {
  vec2 i = floor(p), f = fract(p);
  float d1 = 8.0, d2 = 8.0;
  for (int y = -1; y <= 1; y++)
  for (int x = -1; x <= 1; x++) {
    vec2 g = vec2(float(x), float(y));
    vec2 o = hash2(i + g);
    o = 0.5 + 0.42 * sin(t + 6.2831 * o);
    float d = length(g + o - f);
    if (d < d1) { d2 = d1; d1 = d; } else if (d < d2) { d2 = d; }
  }
  return d2 - d1;
}
// Two warped, drifting networks of thin bright lines; where they cross the light focuses hardest
float caustic(vec2 p, float t) {
  vec2 w = vec2(vnoise(p * 1.3 + t * 0.3), vnoise(p * 1.3 - t * 0.25 + 5.2)) - 0.5;
  p += w * 0.7;
  float a = cellEdge(p, t);
  float b = cellEdge(p * 1.6 + vec2(3.1, 7.7) + w, t * 1.3 + 1.0);
  float la = exp(-a * 15.0), lb = exp(-b * 12.0);
  return la * 0.8 + lb * 0.5 + la * lb * 1.6;
}

void main() {
  vec2 frag = vUv * uRes;
  float asp = uRes.x / uRes.y;
  vec2 sp = vec2((vUv.x - 0.5) * asp, vUv.y - 0.5); // y up
  float t = uTime;

  // Camera above a sandy floor, looking slightly down
  vec3 ro = vec3(0.0, 2.2, 0.0);
  vec3 rd = normalize(vec3(sp.x, sp.y - 0.42, 1.15));
  vec3 deep = mix(vec3(0.006, 0.05, 0.11), vec3(0.16, 0.62, 0.72), uLight);
  vec3 shallow = mix(vec3(0.04, 0.30, 0.46), vec3(0.62, 0.93, 0.95), uLight);
  vec3 col;
  float dist;
  if (rd.y < -0.01) {
    float d = -ro.y / rd.y;
    vec3 p = ro + rd * d;
    dist = d;
    vec2 q = p.xz * 0.9 + vec2(0.0, t * 0.02);
    // Sand: rippled bedforms, grain and pebbles
    float ripple = sin(q.y * 5.0 + fbm(q * 1.2) * 4.0 + q.x * 0.8) * 0.5 + 0.5;
    float grain = vnoise(frag * 0.9) * 0.5 + vnoise(frag * 0.37) * 0.5;
    vec3 sand = mix(vec3(0.70, 0.64, 0.50), vec3(0.97, 0.92, 0.80), uLight);
    sand *= 1.0 - 0.22 * (1.0 - ripple) * exp(-d * 0.18); // ripples fade out before they can alias
    sand *= 0.9 + 0.12 * grain;
    sand *= 0.82 + 0.3 * fbm(q * 0.6);
    // Caustics with dispersion: each channel focuses at a slightly different depth
    float ct = t * 0.8;
    vec2 cq = q * 4.0;
    vec3 c = vec3(caustic(cq, ct), caustic(cq + vec2(0.014), ct), caustic(cq + vec2(0.028), ct));
    float fadeC = exp(-d * 0.16);
    vec3 lightAmt = vec3(mix(0.42, 0.62, uLight)) + c * mix(0.9, 0.85, uLight) * fadeC;
    col = sand * lightAmt;
  } else {
    dist = 40.0;
    col = shallow;
  }
  // Water absorbs red first, then green: distant things fade to deep blue
  vec3 absorb = vec3(0.30, 0.10, 0.06) * mix(1.0, 0.45, uLight);
  vec3 fogC = mix(deep, shallow, smoothstep(-0.25, 0.6, rd.y));
  col *= exp(-absorb * dist * 0.35);
  col = mix(col, fogC, 1.0 - exp(-dist * mix(0.07, 0.045, uLight)));

  // Light shafts fanning down from the surface, swaying with the waves
  vec2 src = vec2(0.15 * sin(t * 0.07), 1.3);
  vec2 rel = vec2(sp.x * 0.85, sp.y) - src;
  float ang = atan(rel.x, -rel.y);
  float shafts = 0.0;
  shafts += pow(vnoise(vec2(ang * 9.0, t * 0.12)), 3.0);
  shafts += 0.7 * pow(vnoise(vec2(ang * 17.0 + 4.0, t * 0.19)), 4.0);
  shafts += 0.5 * pow(vnoise(vec2(ang * 31.0 + 9.0, -t * 0.15)), 5.0);
  float shaftFade = smoothstep(1.9, 0.2, length(rel)) * (0.6 + 0.4 * smoothstep(-0.5, 0.5, sp.y));
  col += vec3(0.55, 0.85, 0.95) * shafts * shaftFade * 0.3;

  // The rippling surface glow at the very top
  float surf = smoothstep(0.22, 0.56, sp.y);
  float sw = fbm(vec2(sp.x * 5.0 + t * 0.12, sp.y * 14.0 - t * 0.3 + fbm(vec2(sp.x * 2.0, t * 0.1)) * 3.0));
  col += vec3(0.6, 0.9, 1.0) * surf * sw * sw * mix(0.7, 0.5, uLight);

  // Marine snow: drifting particles at three depths
  for (int L = 0; L < 3; L++) {
    float fl = float(L);
    float scale = 14.0 + fl * 9.0;
    vec2 pp = vUv * vec2(asp, 1.0) * scale + vec2(t * (0.05 + fl * 0.02), t * (0.12 + fl * 0.05)) + fl * 13.0;
    vec2 cell = floor(pp), fr = fract(pp) - 0.5;
    vec2 h = hash2(cell + fl * 7.0);
    if (h.x > 0.72) {
      vec2 off = (h - 0.5) * 0.7 + 0.08 * vec2(sin(t * 0.5 + h.y * 6.0), cos(t * 0.4 + h.x * 6.0));
      float r = length(fr - off);
      float size = 0.035 + 0.05 * h.y / (1.0 + fl);
      col += vec3(0.75, 0.92, 1.0) * smoothstep(size, 0.0, r) * (0.35 - fl * 0.08) * mix(1.0, 0.6, uLight);
    }
  }

  // Vignette
  float v = smoothstep(1.25, 0.35, length(vec2(sp.x / asp, sp.y) * vec2(1.2, 1.0)));
  col *= mix(0.72, 1.0, v);
  col = col / (1.0 + col * 0.25); // gentle tone map
  gl_FragColor = vec4(pow(col, vec3(0.92)), 1.0);
}`;

function buildOceanScene(host, { light, still }) {
  const W = Math.max(320, innerWidth), H = Math.max(480, innerHeight);
  const canvas = document.createElement("canvas");
  canvas.className = "ocean-gl";
  host.appendChild(canvas);
  const gl = canvas.getContext("webgl", { antialias: false, alpha: false, premultipliedAlpha: false, powerPreference: "low-power" });
  if (!gl) { canvas.remove(); return null; }
  // Keep the pixel count modest: caustics are soft, and phones need the headroom
  const scale = Math.min(window.devicePixelRatio || 1, Math.sqrt(900000 / (W * H)));
  canvas.width = Math.round(W * scale);
  canvas.height = Math.round(H * scale);
  const compile = (type, src) => {
    const sh = gl.createShader(type);
    gl.shaderSource(sh, src);
    gl.compileShader(sh);
    if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(sh));
    return sh;
  };
  const prog = gl.createProgram();
  gl.attachShader(prog, compile(gl.VERTEX_SHADER, "attribute vec2 p; varying vec2 vUv; void main() { vUv = p * 0.5 + 0.5; gl_Position = vec4(p, 0.0, 1.0); }"));
  gl.attachShader(prog, compile(gl.FRAGMENT_SHADER, OCEAN_FRAG));
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog));
  gl.useProgram(prog);
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  const loc = gl.getAttribLocation(prog, "p");
  gl.enableVertexAttribArray(loc);
  gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
  const uTime = gl.getUniformLocation(prog, "uTime");
  gl.uniform2f(gl.getUniformLocation(prog, "uRes"), canvas.width, canvas.height);
  gl.uniform1f(gl.getUniformLocation(prog, "uLight"), light ? 1 : 0);
  gl.viewport(0, 0, canvas.width, canvas.height);

  const t0 = performance.now() - 40000; // start mid-flow
  let raf = 0, last = 0, stopped = false;
  const draw = (now) => {
    gl.uniform1f(uTime, (now - t0) / 1000);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  };
  const frame = (now) => {
    raf = 0;
    if (stopped) return;
    if (now - last >= 33) { last = now; draw(now); } // ~30 fps is plenty for water
    if (!document.hidden) raf = requestAnimationFrame(frame);
  };
  const onVisible = () => { if (!document.hidden && !raf && !stopped && !still) raf = requestAnimationFrame(frame); };
  canvas.addEventListener("webglcontextlost", (e) => { e.preventDefault(); stopped = true; });
  draw(performance.now());
  if (!still) {
    raf = requestAnimationFrame(frame);
    document.addEventListener("visibilitychange", onVisible);
  }
  return () => {
    stopped = true;
    if (raf) cancelAnimationFrame(raf);
    document.removeEventListener("visibilitychange", onVisible);
    const lose = gl.getExtension("WEBGL_lose_context");
    if (lose) lose.loseContext();
  };
}

let motionResizeTimer = 0;
window.addEventListener("resize", () => {
  clearTimeout(motionResizeTimer);
  motionResizeTimer = setTimeout(() => {
    const kind = document.documentElement.getAttribute("data-scene");
    if (kind) syncMotionScene(kind);
  }, 300);
});

/* ==================== ACCESS > SECURITY SENTINEL (2026-11-27, backend/sentinel.py) ==================== */
// The server model's watch on attacks: what it blocked and why, its latest report, and the Host's controls.
let sentinelState = null;
const sentinelOpen = new Map(); // ip -> its intel file (or null while loading): the Details panels left open

const FLAG_BASE = 0x1f1e6;
function flagOf(cc) {
  const c = String(cc || "").toUpperCase();
  return /^[A-Z]{2}$/.test(c) ? String.fromCodePoint(FLAG_BASE + c.charCodeAt(0) - 65, FLAG_BASE + c.charCodeAt(1) - 65) : "";
}

function sentinelIntelLine(i) {
  if (!i) return "";
  const bits = [
    i.category ? `<b>${escapeHtml(i.category)}</b>` : "",
    i.network ? escapeHtml(i.network.replace(/^[A-Z0-9-]+ - /, "").slice(0, 60)) : "",
    i.country ? `${flagOf(i.country)} ${escapeHtml(i.country)}` : "",
    i.ptr ? `<span class="si-mono">${escapeHtml(i.ptr)}</span>` : "",
    i.times_blocked > 1 ? `blocked ${i.times_blocked}×` : "",
  ].filter(Boolean);
  if (!bits.length) return i.looked_up ? "" : `<div class="si-meta">Looking up who this is…</div>`;
  return `<div class="si-intel">${bits.join(" · ")}</div>`;
}

function sentinelDetailHtml(ip) {
  const f = sentinelOpen.get(ip);
  if (f === null) return `<div class="si-detail"><div class="si-meta">Loading…</div></div>`;
  if (!f || f.error) return `<div class="si-detail"><div class="si-meta">${escapeHtml((f && f.error) || "Nothing recorded about this address.")}</div></div>`;
  const lk = f.lookup || {};
  const c = f.client || {};
  const seen = f.seen || {};
  const after = f.after || {};
  const g = f.group || {};
  const row = (k, v) => (v ? `<div class="si-kv"><span>${k}</span><span>${v}</span></div>` : "");
  const list = (arr, fn) => (arr && arr.length ? `<ul class="si-list">${arr.map(fn).join("")}</ul>` : "");
  const req = (e) => `<li><span class="si-mono">${escapeHtml(e.method || "")} ${escapeHtml(e.path || "")}</span>${e.status ? ` → ${escapeHtml(String(e.status))}` : ""}${e.listener === "redirect" ? " (port 80/443)" : ""}${e.at ? ` <span class="si-meta">${escapeHtml(agoText(e.at))}</span>` : ""}</li>`;
  const who = [
    row("Reverse DNS", lk.ptr ? `<span class="si-mono">${escapeHtml(lk.ptr)}</span>${lk.ptr_confirmed ? " (confirmed)" : " (not confirmed)"}` : lk.at ? "none" : ""),
    row("Network", lk.asn ? `AS${escapeHtml(lk.asn)} ${escapeHtml(lk.as_name || "")}` : ""),
    row("Prefix", lk.prefix ? `<span class="si-mono">${escapeHtml(lk.prefix)}</span>` : ""),
    row("Country", lk.country || lk.net_country ? `${flagOf(lk.country || lk.net_country)} ${escapeHtml(lk.country || lk.net_country)}${lk.net_country && lk.country && lk.net_country !== lk.country ? ` (registered in ${escapeHtml(lk.net_country)})` : ""}` : ""),
    row("Registered to", escapeHtml([lk.owner, lk.net_name].filter(Boolean).join(" · "))),
    row("Range", lk.net_range && lk.net_range.trim() !== "-" ? `<span class="si-mono">${escapeHtml(lk.net_range)}</span>` : ""),
    row("Abuse contact", lk.abuse ? `<span class="si-mono">${escapeHtml(lk.abuse)}</span>` : ""),
    row("Kind", escapeHtml(f.category || "")),
    row("Same network", g.same_network ? `${g.same_network} other blocked address${g.same_network === 1 ? "" : "es"}` : ""),
    row("Same range", g.same_range ? `${g.same_range} other blocked address${g.same_range === 1 ? "" : "es"} nearby` : ""),
  ].join("");
  const client = [
    row("Client", escapeHtml((c.kinds || []).join(", "))),
    row("System", escapeHtml(c.os || "")),
    row("Fingerprint", [c.fake_browser ? "<b>claims to be a browser but sends too few headers</b>" : "", c.headers ? `${c.headers} headers` : "",
      c.asked_by_ip ? "asked for the bare IP (mass scanning), not PixelBro's name" : ""].filter(Boolean).join(" · ")),
    row("Header order", seen.header_order ? `<span class="si-mono">${escapeHtml(seen.header_order)}</span>` : ""),
    row("Host asked for", escapeHtml((seen.hosts || []).join(", "))),
    row("Language", escapeHtml((seen.languages || []).join(", "))),
    row("Referer", escapeHtml((seen.referers || []).join(", "))),
    row("User agents", (seen.user_agents || []).map((u) => `<div class="si-mono">${escapeHtml(u)}</div>`).join("")),
  ].join("");
  const totals = seen.requests ? `${seen.requests} suspicious request${seen.requests === 1 ? "" : "s"} to ${seen.pages} page${seen.pages === 1 ? "" : "s"}, first ${escapeHtml(agoText(seen.first))}` : "";
  const hist = list((f.blocks || []).slice().reverse(), (b) => `<li>${escapeHtml(agoText(b.at))}: ${escapeHtml(b.reason || "")} <span class="si-meta">(${b.by === "model" ? "server model" : escapeHtml(b.by || "rule")}, ${escapeHtml(String(b.minutes || ""))} min)</span></li>`);
  return `<div class="si-detail">
    <div class="si-sec"><div class="si-h">Who</div>${who || `<div class="si-meta">${lk.error ? `Lookup failed: ${escapeHtml(lk.error)}` : "Not looked up yet."}</div>`}</div>
    <div class="si-sec"><div class="si-h">How it connects</div>${client || '<div class="si-meta">Blocked before the sentinel kept these details.</div>'}</div>
    <div class="si-sec"><div class="si-h">What got it blocked</div>${totals ? `<div class="si-meta">${totals}</div>` : ""}${list(f.evidence, req) || '<div class="si-meta">Not recorded (blocked before the sentinel kept evidence).</div>'}</div>
    ${after.count ? `<div class="si-sec"><div class="si-h">Tried ${after.count} time${after.count === 1 ? "" : "s"} while blocked</div>${list((after.last || []).slice().reverse(), req)}</div>` : ""}
    <div class="si-sec"><div class="si-h">Block history</div>${hist}</div>
    <div class="si-actions"><button type="button" class="btn-outline" data-sentinel-lookup="${escapeHtml(ip)}">Look up again</button></div>
  </div>`;
}

async function toggleSentinelDetail(ip, reload = false) {
  if (sentinelOpen.has(ip) && !reload) {
    sentinelOpen.delete(ip);
    renderSentinel();
    return;
  }
  sentinelOpen.set(ip, null);
  renderSentinel();
  try {
    const r = reload
      ? await apiFetch(`/api/v1/security/sentinel/intel/lookup?ip=${encodeURIComponent(ip)}`, { method: "POST" })
      : await apiFetch(`/api/v1/security/sentinel/intel?ip=${encodeURIComponent(ip)}`);
    const d = await r.json().catch(() => ({}));
    sentinelOpen.set(ip, r.ok ? d : { error: d.detail || `Couldn't load (${r.status})` });
  } catch (e) {
    sentinelOpen.set(ip, { error: e.message });
  }
  renderSentinel();
}

function agoText(ts) {
  if (!ts) return "never";
  const s = Math.max(0, Math.round(Date.now() / 1000 - ts));
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}

function leftText(min) {
  if (min < 90) return `${min} min left`;
  if (min < 2880) return `${Math.round(min / 60)} h left`;
  return `${Math.round(min / 1440)} days left`;
}

async function loadSentinel() {
  if (!sessionCtx.is_host || !document.getElementById("sentinel-panel")) return;
  try {
    const r = await apiFetch("/api/v1/security/sentinel");
    if (!r.ok) return;
    sentinelState = await r.json();
    renderSentinel();
  } catch (_) {}
}

async function sentinelPost(body, okNote) {
  const r = await apiFetch("/api/v1/security/sentinel", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    alert(data.detail || "That didn't work.");
    return false;
  }
  sentinelState = data;
  renderSentinel();
  return true;
}

function renderSentinel() {
  const st = sentinelState;
  if (!st) return;
  const badge = document.getElementById("sentinel-badge");
  const nBlocks = (st.blocks || []).length;
  const nSubnets = (st.subnet_blocks || []).length;
  const lvl = st.threat_level && st.threat_level !== "quiet" ? ` · ${st.threat_level.replace("_", " ")}` : "";
  if (badge) badge.textContent = st.enabled ? `Watching · ${nBlocks} IP${nSubnets ? ` + ${nSubnets} subnet` : ""} blocked${lvl}` : "Off";
  const sw = document.getElementById("sentinel-enabled");
  if (sw) sw.checked = Boolean(st.enabled);
  const rep = document.getElementById("sentinel-report");
  if (rep) {
    const os = st.os || {};
    const osLine = os.reboot_required ? "The server is waiting for a reboot after a system update." : os.security_updates ? `${os.security_updates} security update(s) waiting on the server.` : "";
    const report = st.report && st.report.text ? `${escapeHtml(st.report.text)}<small>The server model's latest check, ${escapeHtml(agoText(st.report.at))}${st.report.blocked ? ` · blocked ${st.report.blocked}` : ""}</small>` : "";
    const stats = st.stats || {};
    const connDropped = (st.connections && st.connections.dropped_blocked) ? ` · ${st.connections.dropped_blocked} socket-dropped` : "";
    const totals = stats.blocked_total ? `<small>${stats.blocked_total} blocked in total (${stats.by_model || 0} by the model's judgement${stats.subnets_blocked ? `, ${stats.subnets_blocked} subnets` : ""}${connDropped}) · protecting ${st.household_addresses || 0} household address${st.household_addresses === 1 ? "" : "es"}${osLine ? ` · ${escapeHtml(osLine)}` : ""}</small>` : (osLine ? `<small>${escapeHtml(osLine)}</small>` : "");
    rep.innerHTML = report || totals ? `${report || "No attacks seen since the sentinel started."}${totals}` : "";
  }
  const blocks = document.getElementById("sentinel-blocks");
  if (blocks) {
    const subRows = (st.subnet_blocks || []).map((s) => `
      <div class="sentinel-item"><span class="si-sev ${escapeHtml(s.severity || "high")}"></span>
        <div class="si-main"><div class="si-ip">${escapeHtml(s.cidr)} <small>(subnet)</small></div>
          <div>${escapeHtml(s.reason || "")}</div>
          <div class="si-meta">${s.by === "model" ? "The server model's call" : s.by === "host" ? "Blocked by you" : "Subnet wave rule"} · ${escapeHtml(agoText(s.at))} · ${escapeHtml(leftText(s.left_min || 0))}${s.hits ? ` · ${s.hits} tries since` : ""}</div>
        </div>
        <div class="si-buttons">
          <button type="button" class="btn-outline" data-sentinel-unblock="${escapeHtml(s.cidr)}">Unblock</button>
        </div>
      </div>`).join("");
    const ipRows = (st.blocks || []).map((b) => `
      <div class="sentinel-item"><span class="si-sev ${escapeHtml(b.severity || "low")}"></span>
        <div class="si-main"><div class="si-ip">${escapeHtml(b.ip)}${b.category ? ` <small>[${escapeHtml(b.category)}]</small>` : ""}</div>
          <div>${escapeHtml(b.reason || "")}</div>
          ${sentinelIntelLine(b.intel)}
          <div class="si-meta">${b.by === "model" ? "The server model's call" : b.by === "host" ? "Blocked by you" : "Rule"} · ${escapeHtml(agoText(b.at))} · ${escapeHtml(leftText(b.left_min || 0))}${b.hits ? ` · ${b.hits} tries since` : ""}</div>
          ${sentinelOpen.has(b.ip) ? sentinelDetailHtml(b.ip) : ""}</div>
        <div class="si-buttons">
          <button type="button" class="btn-outline" data-sentinel-detail="${escapeHtml(b.ip)}">${sentinelOpen.has(b.ip) ? "Hide" : "Details"}</button>
          <button type="button" class="btn-outline" data-sentinel-unblock="${escapeHtml(b.ip)}">Unblock</button>
        </div>
      </div>`).join("");
    blocks.innerHTML = (subRows || ipRows) ? (subRows + ipRows) : '<div class="sentinel-empty">Nothing blocked right now.</div>';
  }
  const recent = document.getElementById("sentinel-recent");
  if (recent) {
    const items = (st.recent || []).slice(0, 25);
    const watching = (st.watching || []).slice(0, 5).map((w) => `
      <div class="sentinel-item"><span class="si-sev ${w.risk_score >= 55 ? "medium" : ""}"></span><div class="si-main"><div class="si-ip">${escapeHtml(w.ip)}${w.risk_score ? ` <small>risk ${w.risk_score}/100</small>` : ""}</div>
        <div>Watching: ${w.events} odd request${w.events === 1 ? "" : "s"}${w.signals && w.signals.length ? ` (${escapeHtml(w.signals.join(", "))})` : ` (last ${escapeHtml(w.sample || "")})`}</div>
        <div class="si-meta">${escapeHtml(agoText(w.last))}</div></div></div>`).join("");
    recent.innerHTML = watching + (items.length ? items.map((r) => `
      <div class="sentinel-item"><span class="si-sev ${escapeHtml(r.severity || "low")}"></span>
        <div class="si-main">${r.ip ? `<div class="si-ip">${escapeHtml(r.ip)}</div>` : ""}<div>${escapeHtml(r.text || "")}</div>
          <div class="si-meta">${escapeHtml(agoText(r.at))}</div></div></div>`).join("") : (watching ? "" : '<div class="sentinel-empty">All quiet.</div>'));
  }
  const allow = document.getElementById("sentinel-allow-list");
  if (allow) {
    allow.innerHTML = (st.allow || []).map((a) => `<span>${escapeHtml(a)}<button type="button" title="Remove" data-sentinel-disallow="${escapeHtml(a)}">✕</button></span>`).join("");
  }
}

function initSentinelPanel() {
  const panel = document.getElementById("sentinel-panel");
  if (!panel) return;
  panel.addEventListener("click", async (e) => {
    const dt = e.target.closest("[data-sentinel-detail]");
    if (dt) return toggleSentinelDetail(dt.dataset.sentinelDetail);
    const lu = e.target.closest("[data-sentinel-lookup]");
    if (lu) {
      lu.disabled = true;
      lu.textContent = "Looking up…";
      return toggleSentinelDetail(lu.dataset.sentinelLookup, true);
    }
    const ub = e.target.closest("[data-sentinel-unblock]");
    if (ub) {
      if (confirm(`Let ${ub.dataset.sentinelUnblock} reach PixelBro again?`)) await sentinelPost({ unblock: ub.dataset.sentinelUnblock });
      return;
    }
    const da = e.target.closest("[data-sentinel-disallow]");
    if (da) await sentinelPost({ allow_remove: da.dataset.sentinelDisallow });
  });
  const sw = document.getElementById("sentinel-enabled");
  if (sw) sw.addEventListener("change", async () => {
    if (!sw.checked && !confirm("Turn the security sentinel off? Attackers won't be blocked automatically until you turn it back on.")) {
      sw.checked = true;
      return;
    }
    await sentinelPost({ enabled: sw.checked });
  });
  const check = document.getElementById("btn-sentinel-check");
  if (check) check.addEventListener("click", async () => {
    check.disabled = true;
    check.textContent = "Checking…";
    try { await sentinelPost({ check_now: true }); } finally { check.disabled = false; check.textContent = "Check now"; }
  });
  const af = document.getElementById("sentinel-allow-form");
  if (af) af.addEventListener("submit", async (e) => {
    e.preventDefault();
    const inp = document.getElementById("sentinel-allow-input");
    if (inp.value.trim() && (await sentinelPost({ allow_add: inp.value.trim() }))) inp.value = "";
  });
  const bf = document.getElementById("sentinel-block-form");
  if (bf) bf.addEventListener("submit", async (e) => {
    e.preventDefault();
    const inp = document.getElementById("sentinel-block-input");
    if (inp.value.trim() && (await sentinelPost({ block_ip: inp.value.trim(), minutes: 1440 }))) inp.value = "";
  });
  setTimeout(loadSentinel, 1500);
  setInterval(() => {
    const tab = document.getElementById("tab-devices");
    if (tab && tab.classList.contains("active-tab") && !document.hidden) loadSentinel();
  }, 30000);
}

/* ==================== SETTINGS: ONE SECTION AT A TIME (2026-11-27) ==================== */
// The Settings page's panels become sections with a side menu (a row of tabs on narrow windows). Sections the
// viewer may not use (host-only panels hidden by applyPermissionsAndDOMVisibility) drop out of the menu.
const SETTINGS_ICONS = {
  appearance: ["#a855f7", '<path d="M12 3a9 9 0 1 0 0 18c1.1 0 1.6-.9 1.2-1.8-.5-1-.2-2.2 1.1-2.2H17a4 4 0 0 0 4-4c0-5-4-10-9-10z"/><circle cx="7.5" cy="11" r="1.2"/><circle cx="10.5" cy="7.2" r="1.2"/><circle cx="15" cy="7.8" r="1.2"/>'],
  persona: ["#3b82f6", '<path d="M4 5h16v10H8l-4 4z"/><path d="M8 9h8M8 12h5"/>'],
  brain: ["#14b8a6", '<rect x="4" y="4" width="16" height="16" rx="3"/><path d="M9 9h6v6H9z"/><path d="M9 2v2M15 2v2M9 20v2M15 20v2M2 9h2M2 15h2M20 9h2M20 15h2"/>'],
  research: ["#f59e0b", '<circle cx="11" cy="11" r="6"/><path d="m20 20-4.5-4.5"/>'],
  prefs: ["#ec4899", '<path d="M12 20s-7-4.4-7-10a4 4 0 0 1 7-2.6A4 4 0 0 1 19 10c0 5.6-7 10-7 10z"/>'],
  studio: ["#22c55e", '<path d="M4 20 14 10M14 4l2 3 3 1-2 2 1 3-3-1-2 2-1-3-3-1 3-2z"/>'],
};
let settingsSection = "";
try { settingsSection = localStorage.getItem("pixelbro_settings_section") || ""; } catch (_) {}

function settingsPanels() {
  return [...document.querySelectorAll("#settings-pages > .panel-box[data-section]")];
}

function refreshSettingsNav() {
  const nav = document.getElementById("settings-nav");
  if (!nav) return;
  const panels = settingsPanels().filter((p) => p.style.display !== "none");
  if (!panels.length) return;
  if (!panels.some((p) => p.dataset.section === settingsSection)) settingsSection = panels[0].dataset.section;
  const html = '<div class="settings-nav-title">Settings</div>' + panels.map((p) => {
    const [color, path] = SETTINGS_ICONS[p.dataset.sectionIcon] || ["#64748b", '<circle cx="12" cy="12" r="6"/>'];
    const on = p.dataset.section === settingsSection;
    return `<button type="button" class="${on ? "is-active" : ""}" data-settings-section="${escapeHtml(p.dataset.section)}" aria-current="${on ? "page" : "false"}">
      <span class="sn-icon" style="--sn-c:${color}"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${path}</svg></span>
      <span>${escapeHtml(p.dataset.sectionTitle || p.dataset.section)}</span></button>`;
  }).join("");
  if (nav.innerHTML !== html) nav.innerHTML = html;
  settingsPanels().forEach((p) => p.classList.toggle("is-active", p.dataset.section === settingsSection));
}

function initSettingsSections() {
  const nav = document.getElementById("settings-nav");
  if (!nav) return;
  nav.addEventListener("click", (e) => {
    const b = e.target.closest("[data-settings-section]");
    if (!b) return;
    settingsSection = b.dataset.settingsSection;
    try { localStorage.setItem("pixelbro_settings_section", settingsSection); } catch (_) {}
    refreshSettingsNav();
    const tab = document.getElementById("tab-settings");
    if (tab) tab.scrollTo({ top: 0, behavior: "smooth" });
  });
  refreshSettingsNav();
}

/* ==================== PEOPLE: DOSSIERS AND FACTS (2026-11-27) ==================== */
// A list of everyone on the left; the chosen person's dossier on the right: what PixelBro knows about them
// (facts, backend/facts.py, editable), how it talks to them, its summary, traits and what others see. Someone
// else's profile seen from a non-host device only has its shareable part (the server sends nothing more).
const FACT_CATEGORIES = [
  ["identity", "About them"], ["people", "People & pets"], ["work", "Work & school"], ["interests", "Interests"],
  ["preferences", "Likes & dislikes"], ["routine", "Routine"], ["health", "Health"], ["other", "Other"],
];
const peopleState = { selected: "", facts: {}, pins: {}, loading: new Set(), editingFact: 0 };

function canEditPerson(p) {
  const mine = sessionCtx.profile_id || (sessionCtx.is_host ? "usr-host" : "");
  return Boolean(sessionCtx.is_host || (mine && p.profile_id === mine));
}

function initials(name) {
  const parts = String(name || "?").trim().split(/\s+/).filter(Boolean);
  return ((parts[0] || "?")[0] + (parts.length > 1 ? parts[parts.length - 1][0] : "")).toUpperCase();
}

function safeColor(c) {
  const s = String(c || "");
  return /^#[0-9a-f]{3,8}$/i.test(s) ? escapeHtml(s) : "";
}

async function loadFacts(profileId, force = false) {
  if (!profileId || peopleState.loading.has(profileId) || (!force && peopleState.facts[profileId])) return;
  peopleState.loading.add(profileId);
  try {
    const [r, rp] = await Promise.all([
      apiFetch(`/api/v1/profiles/${encodeURIComponent(profileId)}/facts`),
      apiFetch(`/api/v1/profiles/${encodeURIComponent(profileId)}/pins`).catch(() => null),
    ]);
    peopleState.facts[profileId] = r.ok ? (await r.json()).facts || [] : { error: r.status === 403 ? "private" : "Couldn't load." };
    if (rp && rp.ok) peopleState.pins[profileId] = (await rp.json()).pinned || [];
  } catch (_) {
    peopleState.facts[profileId] = { error: "Couldn't load." };
  } finally {
    peopleState.loading.delete(profileId);
  }
  if (peopleState.selected === profileId) renderPersonDetail();
}

function renderUserProfilesUI(profiles) {
  syncActiveProfileSelect();
  const badge = document.getElementById("profiles-count-badge");
  if (badge) badge.textContent = `${profiles.length} ${profiles.length === 1 ? "person" : "people"}`;
  const root = document.getElementById("user-profiles-grid");
  if (!root) return;
  const mine = sessionCtx.profile_id || (sessionCtx.is_host ? "usr-host" : "");
  const visible = profiles.filter((p) => p.profile_id !== "usr-guest" || sessionCtx.is_host);
  if (!visible.some((p) => p.profile_id === peopleState.selected)) {
    peopleState.selected = (visible.find((p) => p.profile_id === mine) || visible[0] || {}).profile_id || "";
  }
  if (!root.querySelector(".people-list")) {
    root.innerHTML = '<div class="people-list" role="tablist" aria-label="People"></div><div class="person-detail" id="person-detail"></div>';
  }
  const list = root.querySelector(".people-list");
  const html = visible.map((p) => {
    const on = p.profile_id === peopleState.selected;
    const color = safeColor(p.avatar_color);
    const sub = p.limited ? (p.role_relation || "Household member") : `${p.role_relation || "Household member"} · ${p.interaction_count || 0} chats`;
    return `<button type="button" class="person-row${on ? " is-active" : ""}" role="tab" aria-selected="${on}" data-person="${escapeHtml(p.profile_id)}">
      <span class="person-avatar" style="${color ? `--pc:${color}` : ""}">${escapeHtml(initials(p.display_name))}</span>
      <span class="person-meta"><span class="person-name">${escapeHtml(p.display_name)}</span><span class="person-sub">${escapeHtml(sub)}</span></span>
      ${p.profile_id === mine ? '<span class="person-tag">You</span>' : ""}
    </button>`;
  }).join("");
  if (list.innerHTML !== html) list.innerHTML = html;
  renderPersonDetail();
}

function dossierCard(title, text, opts = {}) {
  const body = text ? `<p>${escapeHtml(text)}</p>` : `<p class="empty">${escapeHtml(opts.empty || "Nothing yet.")}</p>`;
  return `<div class="dossier-card"><h4>${escapeHtml(title)}${opts.hand ? ' <span class="hand-badge" title="Written by hand: the server keeps it as is">by hand</span>' : ""}</h4>${body}</div>`;
}

function factsSectionHtml(p, editable) {
  const data = peopleState.facts[p.profile_id];
  if (!data) return `<div class="dossier-card"><h4>What PixelBro knows</h4><p class="empty">Loading…</p></div>`;
  if (data.error) {
    return data.error === "private" ? "" : `<div class="dossier-card"><h4>What PixelBro knows</h4><p class="empty">${escapeHtml(data.error)}</p></div>`;
  }
  const byCat = {};
  data.forEach((f) => { (byCat[f.category] = byCat[f.category] || []).push(f); });
  const groups = FACT_CATEGORIES.filter(([c]) => byCat[c]).map(([c, label]) => `
    <div class="facts-group"><h5>${escapeHtml(label)}</h5>
      ${byCat[c].map((f) => {
        const src = f.source === "asked" ? "asked to remember" : f.source === "hand" ? "written by hand" : "learned from chats";
        const scope = f.scope === "private" ? "locked chats only" : "any chat with them";
        const fid = Number(f.id) || 0;
        const mentions = Number(f.mentions) || 0;
        if (peopleState.editingFact === f.id) {
          return `<div class="fact-item" data-fact="${fid}">
            <input class="form-input" data-fact-edit-text value="${escapeHtml(f.fact)}" maxlength="240" style="flex:1" />
            <select class="form-select" data-fact-edit-cat style="width:140px">${FACT_CATEGORIES.map(([cid, cl]) => `<option value="${cid}"${cid === f.category ? " selected" : ""}>${escapeHtml(cl)}</option>`).join("")}</select>
            <span class="fact-btns" style="opacity:1"><button type="button" data-fact-save title="Save">✓</button><button type="button" data-fact-cancel title="Cancel">✕</button></span>
          </div>`;
        }
        return `<div class="fact-item" data-fact="${fid}">
          <span class="fact-text">${escapeHtml(f.fact)}<span class="fact-meta">${escapeHtml(src)} · ${escapeHtml(scope)}${mentions > 1 ? ` · mentioned ${mentions}×` : ""}</span></span>
          ${editable ? `<span class="fact-btns">
            <button type="button" data-fact-scope title="${f.scope === "private" ? "Allow in any chat with them" : "Only use in their locked chats"}">${f.scope === "private" ? "🔒" : "🔓"}</button>
            <button type="button" data-fact-edit title="Edit">✎</button>
            <button type="button" data-fact-delete title="Forget this">🗑</button></span>` : ""}
        </div>`;
      }).join("")}
    </div>`).join("");
  const add = editable ? `
    <form class="fact-add" data-fact-add>
      <input class="form-input" name="fact" maxlength="240" placeholder="Add something PixelBro should know about ${escapeHtml(p.display_name)}…" required />
      <select class="form-select" name="category">${FACT_CATEGORIES.map(([c, l]) => `<option value="${c}">${escapeHtml(l)}</option>`).join("")}</select>
      <label title="Use it in shared chats too (otherwise only in their locked chats)"><input type="checkbox" name="shared" /> Any chat</label>
      <button type="submit" class="btn-crimson">Add</button>
    </form>` : "";
  return `
    <div class="panel-box" style="margin:0">
      <div class="facts-head"><h3>What PixelBro knows</h3><span class="chip-badge">${data.length} saved</span></div>
      <p class="panel-desc" style="margin:0 0 12px">Facts ${escapeHtml(p.display_name)} shared in chat or asked PixelBro to remember. They're private to them${sessionCtx.is_host ? " (and you)" : ""}; facts from a locked chat only come up in their locked chats.</p>
      ${data.length ? `<div class="facts-groups">${groups}</div>` : `<p class="people-empty">Nothing saved yet. Say “remember that…” in a chat, or add one here.</p>`}
      ${add}
    </div>`;
}

function renderPersonDetail() {
  const box = document.getElementById("person-detail");
  if (!box) return;
  const p = (userProfilesList || []).find((x) => x.profile_id === peopleState.selected);
  if (!p) {
    box.innerHTML = '<div class="people-empty">No one here yet.</div>';
    return;
  }
  const editor = document.getElementById("profile-editor-form");
  const editingThis = editor && editor.style.display !== "none" && document.getElementById("prof-edit-id").value === p.profile_id;
  const color = safeColor(p.avatar_color);
  const editable = !p.limited && canEditPerson(p);
  const mine = sessionCtx.profile_id || (sessionCtx.is_host ? "usr-host" : "");
  if (p.limited) {
    box.innerHTML = `
      <div class="person-hero"><span class="person-avatar lg" style="${color ? `--pc:${color}` : ""}">${escapeHtml(initials(p.display_name))}</span>
        <div><h2>${escapeHtml(p.display_name)}</h2><div class="person-sub">${escapeHtml(p.role_relation || "Household member")}${p.honorific ? ` · PixelBro calls them “${escapeHtml(p.honorific)}”` : ""}</div></div></div>
      ${dossierCard("About them", p.public_summary, { empty: "No summary yet." })}
      <p class="pref-hint">This is what everyone in the household can see. Their full dossier is private to them.</p>`;
    return;
  }
  if (!peopleState.facts[p.profile_id]) loadFacts(p.profile_id);
  const traits = Array.isArray(p.learned_traits) ? p.learned_traits : [];
  const devs = Array.isArray(p.linked_devices) && p.linked_devices.length ? p.linked_devices.join(", ") : "";
  const pins = new Set(peopleState.pins[p.profile_id] || []);
  const html = `
    <div class="person-hero">
      <span class="person-avatar lg" style="${color ? `--pc:${color}` : ""}">${escapeHtml(initials(p.display_name))}</span>
      <div>
        <h2>${escapeHtml(p.display_name)}</h2>
        <div class="person-sub">${escapeHtml(p.role_relation || "Household member")} · PixelBro calls them “${escapeHtml(p.honorific || p.display_name)}” · ${Number(p.interaction_count) || 0} chats${devs ? ` · ${escapeHtml(devs)}` : ""}</div>
      </div>
      <div class="person-actions">
        ${editable ? `<button type="button" class="btn-outline${publicPreviews.has(p.profile_id) ? " is-on" : ""}" data-person-preview>${p.profile_id === mine ? "How others see me" : "As others see it"}</button>
          <button type="button" class="btn-crimson" data-person-edit>${editingThis ? "Editing…" : "Edit dossier"}</button>` : '<span class="chip-badge">View only</span>'}
        ${sessionCtx.is_host && p.profile_id !== "usr-host" && p.profile_id !== "usr-guest" ? '<button type="button" class="btn-outline" data-person-delete title="Delete this person">Delete</button>' : ""}
      </div>
    </div>
    <div id="public-preview-${escapeHtml(p.profile_id)}">${publicPreviewHtml(p.profile_id)}</div>
    <div id="person-editor-slot"></div>
    ${factsSectionHtml(p, editable)}
    <div class="dossier-grid">
      ${dossierCard("PixelBro's summary", p.bio_summary, { hand: pins.has("bio_summary"), empty: "Still getting to know them." })}
      ${dossierCard("How they talk", p.humor_and_tone, { hand: pins.has("humor_and_tone") })}
      ${dossierCard("How PixelBro answers them", p.response_directive, { hand: pins.has("response_directive") })}
      ${dossierCard("What others see", p.public_summary, { hand: pins.has("public_summary"), empty: "No public summary yet." })}
    </div>
    <div class="dossier-card"><h4>Personality, interests &amp; running jokes</h4>
      ${traits.length ? `<div class="trait-list">${traits.map((t) => `<span class="trait-pill">${escapeHtml(t)}</span>`).join("")}</div>` : '<p class="empty">Listening for what they\'re into…</p>'}
    </div>
    ${Array.isArray(p.style_requests) && p.style_requests.length ? `<div class="dossier-card"><h4>Asked PixelBro to</h4><div class="trait-list">${p.style_requests.map((t) => `<span class="trait-pill">${escapeHtml(t)}</span>`).join("")}</div></div>` : ""}`;
  // Keep the editor (a real form with its own listeners) alive across re-renders: park it in its home panel first
  if (editor && box.contains(editor)) {
    const home = document.querySelector(".profile-vault-panel");
    if (home) home.appendChild(editor);
  }
  box.innerHTML = html;
  if (editingThis && editor) document.getElementById("person-editor-slot").appendChild(editor);
}

function initPeopleView() {
  const root = document.getElementById("user-profiles-grid");
  if (!root) return;
  root.addEventListener("click", async (e) => {
    const row = e.target.closest("[data-person]");
    if (row) {
      peopleState.selected = row.dataset.person;
      peopleState.editingFact = 0;
      const editor = document.getElementById("profile-editor-form");
      if (editor && editor.closest("#person-detail")) {
        editor.style.display = "none";
        document.querySelector(".profile-vault-panel").appendChild(editor);
      }
      renderUserProfilesUI(userProfilesList || []);
      return;
    }
    const pid = peopleState.selected;
    if (e.target.closest("[data-person-edit]")) {
      window.openProfileEditor(pid);
      const editor = document.getElementById("profile-editor-form");
      const slot = document.getElementById("person-editor-slot");
      if (editor && slot) {
        slot.appendChild(editor);
        editor.style.display = "block";
        editor.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
      return;
    }
    if (e.target.closest("[data-person-preview]")) return window.togglePublicPreview(pid);
    if (e.target.closest("[data-person-delete]")) return window.deleteUserProfileById && window.deleteUserProfileById(pid);
    const item = e.target.closest("[data-fact]");
    if (!item) return;
    const fid = Number(item.dataset.fact);
    const fact = (peopleState.facts[pid] || []).find && (peopleState.facts[pid] || []).find((f) => f.id === fid);
    const base = `/api/v1/profiles/${encodeURIComponent(pid)}/facts/${fid}`;
    const send = async (method, body) => {
      const r = await apiFetch(base, { method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
      if (!r.ok) {
        const err = await r.json().catch(() => ({}));
        alert(err.detail || "That didn't work.");
      }
      peopleState.editingFact = 0;
      await loadFacts(pid, true);
    };
    if (e.target.closest("[data-fact-edit]")) {
      peopleState.editingFact = fid;
      renderPersonDetail();
      const inp = document.querySelector("[data-fact-edit-text]");
      if (inp) inp.focus();
    } else if (e.target.closest("[data-fact-cancel]")) {
      peopleState.editingFact = 0;
      renderPersonDetail();
    } else if (e.target.closest("[data-fact-save]")) {
      const text = item.querySelector("[data-fact-edit-text]").value.trim();
      const cat = item.querySelector("[data-fact-edit-cat]").value;
      if (text) await send("PATCH", { fact: text, category: cat });
    } else if (e.target.closest("[data-fact-scope]") && fact) {
      await send("PATCH", { scope: fact.scope === "private" ? "shared" : "private" });
    } else if (e.target.closest("[data-fact-delete]") && fact) {
      if (confirm(`PixelBro will forget: “${fact.fact}”`)) await send("DELETE");
    }
  });
  root.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.matches("[data-fact-edit-text]")) {
      e.preventDefault();
      const save = e.target.closest("[data-fact]").querySelector("[data-fact-save]");
      if (save) save.click();
    } else if (e.key === "Escape" && peopleState.editingFact) {
      peopleState.editingFact = 0;
      renderPersonDetail();
    }
  });
  root.addEventListener("submit", async (e) => {
    const form = e.target.closest("[data-fact-add]");
    if (!form) return;
    e.preventDefault();
    const pid = peopleState.selected;
    const fd = new FormData(form);
    const r = await apiFetch(`/api/v1/profiles/${encodeURIComponent(pid)}/facts`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fact: String(fd.get("fact") || "").trim(), category: fd.get("category"), scope: fd.get("shared") ? "shared" : "private" }),
    });
    if (!r.ok) {
      const err = await r.json().catch(() => ({}));
      alert(err.detail || "Couldn't save that.");
      return;
    }
    await loadFacts(pid, true);
  });
}

function initThemeSwitcher() {
  // The motion-sensor shine was removed (iOS forgets motion permission on every load); drop its saved keys
  try { ["pixelbro_tilt", "pixelbro_tilt_asked", "pixelbro_tilt_pref"].forEach((k) => localStorage.removeItem(k)); } catch (_) {}
  applyThemePreference();
  if (prefersLightQuery) {
    const onSystemChange = () => {
      if (getThemePreference().mode === "auto") applyThemePreference();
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
  // (theme and mode buttons are handled by the page-wide listener next to applyThemePreference; the menu stays open)
  document.addEventListener("click", (e) => {
    if (!menu.hidden && !menu.contains(e.target) && !btn.contains(e.target)) close();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !menu.hidden) close();
  });
}

/* ==================== SWIPE DOWN TO DISMISS (PHONE BOTTOM SHEETS) ==================== */
// On the touch layout every bottom sheet can be dragged down by its top strip (the grab handle and header)
// and let go to close it. A short drag or a slow one springs back; a long or quick flick closes. The sheet's
// normal close action runs, so anything a close button would do (cleanup, unsaved-state handling) still happens.
// The pairing gate is never dismissible.
const SHEET_GRAB_ZONE = 76; // px from the sheet's top edge where a drag can start
const SWIPE_SHEETS = [
  { find: (t) => t.closest(".role-sheet:not([hidden])"), close: () => closeRoleSheet() },
  { find: (t) => t.closest(".file-viewer:not([hidden])"), close: () => closeFileViewer() },
  { find: (t) => t.closest(".msg-context-menu:not([hidden])"), close: () => closeMessageMenu() },
  { find: (t) => t.closest(".hud-deck.open"), close: (el) => { const b = el.querySelector(".hud-close-btn"); if (b) b.click(); else el.classList.remove("open"); } },
  {
    find: (t) => {
      const card = t.closest(".modal-backdrop.open > .modal-card");
      return card && card.parentElement.id !== "pairing-gate-modal" ? card : null;
    },
    close: (card) => {
      const backdrop = card.parentElement;
      // Prefer the modal's own close / cancel control so its handler runs
      const btn = card.querySelector("#btn-archive-close, #btn-close-lightbox, #btn-cancel-shutdown, .hud-close-btn, .role-sheet-close, [data-dismiss]");
      if (btn) btn.click();
      if (backdrop.classList.contains("open")) backdrop.classList.remove("open");
    },
  },
];

function initSheetSwipe() {
  let drag = null; // { el, close, y0, t0, dy, active, h }
  const reset = (el) => {
    el.style.transition = "";
    el.style.translate = "";
  };
  document.addEventListener("touchstart", (e) => {
    drag = null;
    if (!document.body.classList.contains("remote-mode") || e.touches.length !== 1) return;
    const target = e.target;
    if (target.closest("input, textarea, select, [contenteditable='true']")) return;
    for (const s of SWIPE_SHEETS) {
      const el = s.find(target);
      if (!el) continue;
      const rect = el.getBoundingClientRect();
      const y = e.touches[0].clientY;
      // Only sheets docked at the bottom of the screen, and only from their top strip
      if (rect.bottom < window.innerHeight - 4 || y - rect.top > SHEET_GRAB_ZONE) return;
      drag = { el, close: s.close, x0: e.touches[0].clientX, y0: y, t0: performance.now(), dy: 0, active: false, h: rect.height };
      return;
    }
  }, { passive: true });

  document.addEventListener("touchmove", (e) => {
    if (!drag) return;
    const t = e.touches[0];
    const dy = t.clientY - drag.y0;
    const dx = t.clientX - drag.x0;
    if (!drag.active) {
      if (Math.abs(dy) < 6 && Math.abs(dx) < 6) return;
      // A sideways or upward move is not a dismiss gesture: let it scroll normally
      if (dy <= 0 || Math.abs(dx) > Math.abs(dy)) { drag = null; return; }
      drag.active = true;
      drag.el.style.transition = "none";
    }
    e.preventDefault();
    drag.dy = Math.max(0, dy);
    drag.el.style.translate = `0 ${drag.dy}px`;
  }, { passive: false });

  const finish = () => {
    if (!drag) return;
    const d = drag;
    drag = null;
    if (!d.active) return;
    const speed = d.dy / Math.max(1, performance.now() - d.t0); // px per ms
    const dismiss = d.dy > Math.min(140, d.h * 0.28) || (speed > 0.55 && d.dy > 36);
    d.el.style.transition = "translate 0.22s cubic-bezier(0.2, 0.8, 0.2, 1)";
    if (!dismiss) {
      d.el.style.translate = "0 0";
      setTimeout(() => reset(d.el), 240);
      return;
    }
    d.el.style.translate = `0 ${d.h + 40}px`;
    setTimeout(() => {
      d.close(d.el);
      // Put it back for next time once it's hidden
      setTimeout(() => reset(d.el), 30);
    }, 200);
  };
  document.addEventListener("touchend", finish);
  document.addEventListener("touchcancel", finish);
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
      <div class="msg-meta-bar"><span class="msg-badge">PixelBro · rewriting…</span></div>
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
/* ==================== PIXELBRO'S FREE TIME (Settings) ==================== */
async function loadStudioPanel() {
  if (!canAdminNow() || !document.getElementById("studio-panel")) return;
  let st;
  try {
    const r = await apiFetch("/api/v1/studio");
    if (!r.ok) return;
    st = await r.json();
  } catch (_) { return; }
  const cfg = st.settings || {};
  setText(document.getElementById("studio-badge"), st.running ? "CREATING" : cfg.enabled ? `${st.count} MADE` : "OFF");
  document.getElementById("studio-enabled").checked = !!cfg.enabled;
  document.getElementById("studio-every").value = String(cfg.every_hours || 3);
  // GIFs and artwork are programs that only run in the macOS sandbox, so the brain's Linux server can't make them
  const possible = Array.isArray(st.possible_kinds) ? st.possible_kinds : null;
  document.querySelectorAll("[data-studio-kind]").forEach((cb) => {
    const ok = !possible || possible.includes(cb.dataset.studioKind);
    cb.checked = ok && (cfg.kinds || []).includes(cb.dataset.studioKind);
    cb.disabled = !ok;
    cb.closest("label").classList.toggle("is-disabled", !ok);
  });
  document.querySelectorAll("#studio-kind option").forEach((o) => { o.disabled = !!(o.value && possible && !possible.includes(o.value)); });
  const note = document.getElementById("studio-sandbox-note");
  if (note) note.hidden = st.sandbox !== false;
  document.getElementById("btn-studio-create").disabled = !!st.running;
  document.getElementById("btn-studio-create").textContent = st.running ? "He's making something…" : "Create something now";
  const me = st.self || {};
  const chips = (list) => (list || []).map((x) => `<span class="studio-chip">${escapeHtml(x)}</span>`).join("");
  setHtml(document.getElementById("studio-self"), `
    <p class="studio-summary-text">${escapeHtml(me.summary || "")}</p>
    ${me.traits && me.traits.length ? `<div class="studio-chips"><b>Traits</b>${chips(me.traits)}</div>` : ""}
    ${me.interests && me.interests.length ? `<div class="studio-chips"><b>Into lately</b>${chips(me.interests)}</div>` : ""}
    ${me.likes_making && me.likes_making.length ? `<div class="studio-chips"><b>Likes making</b>${chips(me.likes_making)}</div>` : ""}
    <div class="studio-mood">Mood: ${escapeHtml(me.mood || "curious")} · ${Number(me.creations) || 0} creation${Number(me.creations) === 1 ? "" : "s"} so far</div>`);
  const ta = document.getElementById("studio-summary");
  if (ta && document.activeElement !== ta) ta.value = me.summary || "";
}

function initStudioPanel() {
  const btn = document.getElementById("btn-studio-create");
  if (!btn) return;
  const status = (t, bad = false) => {
    const el = document.getElementById("studio-status");
    el.textContent = t;
    el.classList.toggle("is-error", bad);
  };
  const post = async (url, body, okText) => {
    try {
      const r = await apiFetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) return status(data.detail || "Couldn't do that.", true);
      status(okText);
      loadStudioPanel();
    } catch (_) { status("Couldn't reach PixelBro.", true); }
  };
  btn.addEventListener("click", () => {
    const kind = document.getElementById("studio-kind").value;
    const idea = document.getElementById("studio-idea").value.trim();
    post("/api/v1/studio/create", { kind, idea }, "He's on it. It'll appear in Gallery › AI-Gen when it's done.");
    document.getElementById("studio-idea").value = "";
  });
  document.getElementById("btn-studio-save").addEventListener("click", () => {
    const kinds = [...document.querySelectorAll("[data-studio-kind]")].filter((c) => c.checked).map((c) => c.dataset.studioKind);
    post("/api/v1/studio/settings", { enabled: document.getElementById("studio-enabled").checked,
      every_hours: Number(document.getElementById("studio-every").value), kinds }, "Saved.");
  });
  document.getElementById("btn-studio-self-save").addEventListener("click", () => {
    post("/api/v1/studio/self", { summary: document.getElementById("studio-summary").value }, "Personality saved.");
  });
  document.getElementById("btn-studio-self-reset").addEventListener("click", () => {
    if (confirm("Reset PixelBro's personality to how he started? His creations stay.")) post("/api/v1/studio/self", { reset: true }, "Personality reset.");
  });
}

/* ==================== PIXEL NETWORK (Network tab, Host only) ==================== */
// The server's devices (backend/network.py): each Mac and GPU helper, what it can do, and for helpers the jobs
// they take and the chat models they use.
const NET_ROLE_LABELS = [["diffusion", "Pictures"], ["music", "Songs and movie scores"], ["coding", "Coding"],
  ["reasoning", "Deep reasoning"], ["standby", "Backup chat (and chat while no Mac is online)"]];
const NET_MODEL_LABELS = [["coding", "Coding"], ["reasoning", "Deep reasoning"], ["standby", "Backup chat"]];
let networkState = null;

function networkDeviceHtml(d) {
  const chips = ["chat", "image", "music", "video"].filter((k) => d.can && d.can[k])
    .map((k) => `<span class="chip-badge">${{ chat: "CHAT", image: "PICTURES", music: "SONGS", video: "VIDEO" }[k]}</span>`).join(" ");
  const isLegion = d.id === "legion";
  const upd = legionUpdateState || {};
  const canUpdate = isLegion && d.online && !d.busy && upd.key_set && upd.update_available;
  const kind = d.kind === "mac" ? (d.primary ? "Mac · the main one" : "Mac") : (isLegion ? "GPU helper · the Legion" : "GPU helper");
  const state = !d.online ? escapeHtml(d.error || "Offline") : d.busy ? escapeHtml(d.busy.label || "Working") : d.paused ? "Paused on the PC" : "Ready";
  // Hardware tier (backend/device_tiers.py): what this machine's hardware can and can't do
  const hw = d.hardware_tier || {};
  const hwJobs = hw.jobs || [];
  const hwNo = (role) => { const j = hwJobs.find((x) => x.job === role); return j && !j.ok ? (j.why || "not on this hardware") : ""; };
  const noJobs = hwJobs.filter((j) => !j.ok && (d.kind === "mac" ? j.job !== "standby" : !["main", "vision", "video"].includes(j.job)));
  const tierLine = d.online && hw.tier_label ? `<div class="network-device-tier"><b>${escapeHtml(hw.tier_label)}</b>${noJobs.length ? ` · not on this hardware: ${noJobs.map((j) => `<span title="${escapeHtml(j.why)}">${escapeHtml(j.name)}</span>`).join(", ")}` : " · every job"}</div>` : "";
  let settings = "";
  if (d.kind === "worker") {
    const models = d.chat_models || [];
    // Offline, the PC's model list is unknown: don't flag every model as missing
    const has = (m) => !d.online || models.includes(m) || models.includes(m.includes(":") ? m : `${m}:latest`);
    const hint = (role) => {
      if (!d.online) return "";
      if (role === "diffusion") return d.can.image ? "" : "(not set up on the PC)";
      if (role === "music") return d.can.music ? "" : "(ACE-Step isn't installed on the PC)";
      if (!d.can.chat) return "(Ollama isn't running on the PC)";
      const m = (d.models || {})[role];
      return m && !has(m) ? `(${escapeHtml(m)} isn't downloaded on the PC)` : "";
    };
    const sel = (role) => {
      const current = (d.models || {})[role] || "";
      const opts = [...models];
      if (current && !has(current)) opts.unshift(current);
      return `<select class="form-select" data-net-model="${role}">${opts.map((m) => `<option value="${escapeHtml(m)}"${m === current || m === `${current}:latest` ? " selected" : ""}>${escapeHtml(m)}${has(m) ? "" : " (not on the PC)"}</option>`).join("")}</select>`;
    };
    settings = `<details class="network-device-settings" data-node="${escapeHtml(d.id)}">
      <summary>Jobs and models</summary>
      <div class="legion-roles">
        ${NET_ROLE_LABELS.map(([r, label]) => {
          const no = hwNo(r);  // the hardware can't: the server never sends it this job, whatever the box says
          return `<label class="checkbox-row${no ? " is-disabled" : ""}"><input type="checkbox" data-net-role="${r}"${(d.roles || {})[r] && !no ? " checked" : ""}${no ? " disabled" : ""} /> <span>${label} <small>${no ? `(${escapeHtml(no)})` : hint(r)}</small></span></label>`;
        }).join("")}
        <label class="checkbox-row"><input type="checkbox" data-net-private${d.allow_private ? " checked" : ""} /> <span>Private chats too <small>(off: their jobs stay on a Mac)</small></span></label>
      </div>
      <div class="legion-models">
        ${NET_MODEL_LABELS.map(([r, label]) => `<div class="form-row"><label>${label}</label>${sel(r)}</div>`).join("")}
      </div>
      <div class="pref-actions">
        <button type="button" class="btn-crimson network-save">Save</button>
        <span class="pref-status network-save-status"></span>
      </div>
    </details>`;
  }
  return `<div class="network-device${d.online ? "" : " is-offline"}" data-node="${escapeHtml(d.id)}">
    <div class="network-device-top">
      <span class="legion-dot${d.online && !d.paused ? " is-on" : ""}"></span>
      <div class="network-device-main">
        <div class="network-device-name">${escapeHtml(d.name)} <span class="network-device-kind">${kind}</span></div>
        <div class="network-device-sub">${state}${d.online && d.version ? ` · ${d.kind === "mac" ? "node" : "worker"} ${escapeHtml(d.version)}` : ""}${d.address ? ` · ${escapeHtml(d.address)}` : ""}</div>
        <div class="network-device-can">${d.online ? chips : ""}</div>
        ${tierLine}
      </div>
      <div class="network-device-actions">
        ${canUpdate ? `<button type="button" class="btn-crimson network-update">Update to ${escapeHtml(upd.local_version || "new version")}${upd.local_build ? ` · build ${escapeHtml(String(upd.local_build))}` : ""}</button>` : ""}
        ${d.id === "mac" ? "" : `<button type="button" class="btn-outline btn-danger network-remove" data-node="${escapeHtml(d.id)}" data-name="${escapeHtml(d.name)}">Remove</button>`}
      </div>
    </div>
    ${settings}
  </div>`;
}

async function loadNetworkPanel(force = false) {
  const panel = document.getElementById("network-panel");
  if (!panel || !sessionCtx.is_host || !isBrainServer()) return;
  let data;
  try {
    const r = await apiFetch("/api/v1/network");
    if (!r.ok) return;
    data = await r.json();
  } catch (_) { return; }
  networkState = data;
  const devs = data.devices || [];
  setText(document.getElementById("network-badge"), `${devs.filter((d) => d.online).length} OF ${devs.length} ONLINE`);
  // Don't redraw under someone editing a device's jobs and models
  if (!force && panel.querySelector(".network-device-settings[open]")) return;
  setHtml(document.getElementById("network-devices"), devs.length ? devs.map(networkDeviceHtml).join("")
    : `<div class="network-device-sub">No devices yet. Add one below.</div>`);
}

function initNetworkPanel() {
  const panel = document.getElementById("network-panel");
  if (!panel) return;
  const status = (t, bad) => { const el = document.getElementById("network-status"); setText(el, t); el.classList.toggle("is-error", !!bad); };
  const refresh = document.getElementById("btn-network-refresh");
  if (refresh) refresh.addEventListener("click", () => { loadNetworkPanel(true); loadLegionPanel(true); });
  document.getElementById("network-devices").addEventListener("click", async (e) => {
    if (e.target.closest(".network-update")) { await loadLegionUpdateInfo(); openLegionUpdate(); return; }
    const save = e.target.closest(".network-save");
    if (save) {
      const box = save.closest(".network-device-settings");
      const out = box.querySelector(".network-save-status");
      const roles = {}, models = {};
      box.querySelectorAll("[data-net-role]").forEach((cb) => { roles[cb.dataset.netRole] = cb.checked; });
      box.querySelectorAll("[data-net-model]").forEach((sel) => { if (sel.value) models[sel.dataset.netModel] = sel.value; });
      const allow = box.querySelector("[data-net-private]").checked;
      out.textContent = "Saving…";
      try {
        const r = await apiFetch(`/api/v1/network/devices/${encodeURIComponent(box.dataset.node)}/preferences`, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ roles, models, allow_private: allow }) });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) { out.textContent = data.detail || "Couldn't save."; out.classList.add("is-error"); return; }
        out.textContent = "Saved.";
        out.classList.remove("is-error");
        setTimeout(() => { box.open = false; loadNetworkPanel(true); }, 900);
      } catch (_) { out.textContent = "Couldn't reach PixelBro."; }
      return;
    }
    const b = e.target.closest(".network-remove");
    if (!b) return;
    if (!confirm(`Remove ${b.dataset.name} from the Pixel Network? To use it again, it has to join again with a new installer or invite.`)) return;
    const r = await apiFetch(`/api/v1/network/devices/${encodeURIComponent(b.dataset.node)}`, { method: "DELETE" });
    if (!r.ok) alert((await r.json().catch(() => ({}))).detail || "Couldn't remove it.");
    loadNetworkPanel(true);
  });
  // Add a device: Windows PC / Linux PC / Mac, with what each gets today (GET /api/v1/network/install-info)
  let netKind = "windows", installInfo = null;
  const esc = (t) => String(t ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const list = (items) => `<ul>${items.map((i) => `<li>${i}</li>`).join("")}</ul>`;
  const renderAdd = () => {
    const i = installInfo || {};
    const ver = i.worker_version ? `worker ${esc(i.worker_version)}` : "the current worker";
    // The hardware tiers for this kind of device (tiers.py): the installer profiles the machine and picks one
    const tiers = (i.tiers || []).filter((t) => (netKind === "mac" ? t.kind === "mac" : t.kind === "worker"));
    const tierTable = tiers.length ? `<h4>What it gets (the installer checks the hardware and picks)</h4>
      <div class="net-tier-table">${tiers.map((t) => `<div class="net-tier-row">
        <div class="net-tier-name"><b>${esc(t.label)}</b><small>${esc(t.summary)}</small></div>
        <div class="net-tier-jobs">${t.jobs.map((j) => `<span class="chip-badge">${esc(j.toUpperCase())}</span>`).join(" ")}
          <small>${[t.image.length ? `Pictures: ${esc(t.image.map((m) => m.split("/").pop()).join(", "))}` : "",
                    t.music.length ? `Songs: ${esc(t.music.map((m) => m.replace("acestep-v15-", "")).join(", "))}` : "",
                    t.text.length ? `Text: ${esc(t.text.join(", "))}` : "", t.video ? "Video: LTX-2.3" : ""].filter(Boolean).join(" · ")}</small></div>
        <div class="net-tier-size">~${esc(t.download_gb)} GB</div></div>`).join("")}</div>
      <p class="pref-hint">Short on disk space? The installer leaves out the optional models (video, XL songs, coding, deep reasoning) until it fits, and says what it skipped. The server never sends a device a job its hardware can't run.</p>` : "";
    const body = {
      windows: `<h4>Needs</h4>${list(["Windows 10 or 11 (64-bit). An NVIDIA GPU with 4 GB+ video memory for pictures and songs (RTX 50-series needs driver 570+); without one it joins as a text-only helper", "Tailscale (the installer adds it)"])}
        ${tierTable}
        <p class="pref-hint">Updates: signed by the server and installed by the PC itself (${ver}).</p>
        <h4>Steps</h4><ol><li>Download the installer below and copy <code>PixelBroWorker.zip</code> to the PC.</li><li>Unzip it and double-click <b>Install PixelBro Worker</b> (Windows asks for administrator permission once).</li><li>It checks the PC, installs what its hardware can run, starts at sign-in and joins the network by itself.</li></ol>`,
      linux: `<h4>Needs</h4>${list(["Ubuntu or Debian (64-bit x86); your normal user with sudo", "An NVIDIA driver (<code>sudo ubuntu-drivers install</code>) for pictures and songs; without a GPU it joins as a text-only helper"])}
        ${tierTable}
        <p class="pref-hint">Updates: signed by the server and installed by the PC itself (${ver}).</p>
        <h4>Steps</h4><ol><li>Download the installer below and copy <code>PixelBroWorker-linux.tar.gz</code> to the PC.</li><li>Run <code>tar -xzf PixelBroWorker-linux.tar.gz &amp;&amp; cd PixelBroWorker &amp;&amp; ./install_linux.sh</code></li><li>It checks the PC, installs what its hardware can run (uv, Ollama, Tailscale, models), runs as a service that starts at boot, opens its port over Tailscale only, and joins by itself.</li></ol>`,
      mac: `<h4>Needs</h4>${list(["An Apple Silicon Mac (M1 or newer) with macOS 14+ and 8 GB+ memory. Intel Macs can't run the engines", "Nothing copied from this Mac: the installer downloads PixelBro's code, Python, the engines and the models itself", "Tailscale (the installer adds it; it asks for your Mac password once)"])}
        ${tierTable}
        <h4>Steps</h4><ol><li>Download the installer below on the new Mac (or copy <code>PixelBroNode-mac.tar.gz</code> to it) and double-click it to unpack.</li><li>In the folder, right-click <b>Install PixelBro Node.command</b> &gt; Open (or run <code>zsh install_mac.sh</code> in Terminal there).</li><li>It checks the Mac, installs what its memory can run into <code>~/PixelBroNode</code>, starts the node at login and joins by itself.</li></ol>`,
    }[netKind];
    document.getElementById("net-add-body").innerHTML = body + (i.server_tailscale ? `<p class="pref-hint">New devices reach this server at <code>${esc(i.join_url)}</code> over Tailscale.</p>` : `<p class="pref-hint is-error">This server isn't on Tailscale, so new devices couldn't reach it.</p>`);
    document.getElementById("network-tskey-row").hidden = false;
    setText(document.getElementById("btn-network-installer"), { windows: "Download Windows installer", linux: "Download Linux installer", mac: "Download Mac installer" }[netKind]);
    document.getElementById("network-mac-cmd").hidden = true;
    status("With a Tailscale auth key the device also joins Tailscale by itself; otherwise log it in when asked. The installer's invite works once, for 24 hours.");
  };
  document.querySelectorAll("[data-net-kind]").forEach((btn) => btn.addEventListener("click", () => {
    netKind = btn.dataset.netKind;
    document.querySelectorAll("[data-net-kind]").forEach((b) => b.classList.toggle("is-selected", b === btn));
    renderAdd();
  }));
  (async () => {
    try { const r = await apiFetch("/api/v1/network/install-info"); if (r.ok) installInfo = await r.json(); } catch (_) {}
    renderAdd();
  })();
  document.getElementById("btn-network-installer").addEventListener("click", async () => {
    const label = document.getElementById("network-label").value.trim();
    status("Making the installer…");
    try {
      const r = await apiFetch("/api/v1/network/installer", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ platform: netKind, label, tailscale_authkey: document.getElementById("network-tskey").value.trim() }) });
      if (!r.ok) return status((await r.json().catch(() => ({}))).detail || "Couldn't make it.", true);
      const name = { linux: "PixelBroWorker-linux.tar.gz", mac: "PixelBroNode-mac.tar.gz", windows: "PixelBroWorker.zip" }[netKind];
      const url = URL.createObjectURL(await r.blob());
      const a = document.createElement("a");
      a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
      document.getElementById("network-tskey").value = "";
      status({
        linux: `Downloaded ${name}. Follow the steps above on the PC: it joins by itself when it's done.`,
        mac: `Downloaded ${name}. On the new Mac, unpack it and open "Install PixelBro Node.command": it joins by itself when it's done.`,
        windows: `Downloaded ${name}. Copy it to the PC, unzip it, and double-click "Install PixelBro Worker". It joins by itself when it's done.`,
      }[netKind]);
    } catch (_) { status("Couldn't reach PixelBro.", true); }
  });
  setInterval(() => {
    const tab = document.getElementById("tab-network");
    if (tab && tab.classList.contains("active-tab") && !document.hidden) loadNetworkPanel();
  }, 15000);
}

/* ==================== LEGION GPU HELPER (Network tab, Host only) ==================== */
// A Windows PC running legion_worker takes images, songs, coding, reasoning and busy-time chat (backend/legion.py).
const LEGION_ROLES = ["diffusion", "music", "coding", "reasoning", "standby"];
let legionState = null;

async function loadLegionPanel(refresh = false) {
  if (!sessionCtx.is_host || !document.getElementById("legion-panel")) return;
  try {
    const r = await apiFetch(`/api/v1/legion${refresh ? "?refresh=1" : ""}`);
    if (r.ok) renderLegionPanel(await r.json());
  } catch (_) {}
  loadLegionUpdateInfo();
}

// ---- Signed remote updates for the Legion's worker (backend/legion_update.py)
let legionUpdateState = null;

async function loadLegionUpdateInfo() {
  const info = document.getElementById("legion-update-info");
  if (!info || !sessionCtx.is_host) return null;
  try {
    const r = await apiFetch("/api/v1/legion/update");
    if (!r.ok) return null;
    const st = await r.json();
    legionUpdateState = st;
    if (isBrainServer()) loadNetworkPanel();
    const setup = document.getElementById("legion-update-setup");
    const actions = document.getElementById("legion-update-actions");
    // The server makes and keeps the update key and its passphrase (backend/keyvault.py): nothing to set or remember
    setup.hidden = true;
    actions.hidden = !st.update_available;
    document.getElementById("legion-update-remember").hidden = true;
    document.getElementById("legion-update-remembered").hidden = true;
    let text;
    if (!st.online) text = "Updates are signed by the server with its own key. The Legion is offline right now.";
    else if (st.legion_state === "no updater" || st.legion_state === "no key")
      text = `Updates are signed by the server. Run the worker installer on the PC once: that installs the updater and pins the update key${st.legion_state === "no updater" ? ` (the PC runs worker ${st.legion_version || "?"}, which can't update itself yet)` : ""}.`;
    else if (st.update_available) text = `An update is ready: worker ${st.local_version}${st.local_build ? ` · build ${st.local_build}` : ""} (the Legion runs ${st.legion_version}${st.legion_build ? ` · build ${st.legion_build}` : ""}).`;
    else text = `The Legion is up to date (worker ${st.legion_version}${st.legion_build ? ` · build ${st.legion_build}` : ""}).`;
    if (st.last && st.last.result === "rolled back") text += ` The last update (build ${st.last.build}) was rolled back: ${st.last.why || "it wouldn't stay running"}.`;
    info.textContent = text;
    return st;
  } catch (_) {
    return null;
  }
}

function openLegionUpdate() {
  const modal = document.getElementById("legion-update-modal");
  if (!modal) return;
  const st = legionUpdateState;
  const remembered = true;  // the server signs with its own key: no passphrase to enter
  setText(document.getElementById("legion-update-desc"),
    `There is newer worker software for the Legion${st && st.local_version ? ` (worker ${st.local_version}${st.local_build ? ` · build ${st.local_build}` : ""})` : ""}. The server signs it with its own key; the PC checks the signature, installs it (with any new Python packages; new models download afterwards) and restarts. That takes about a minute, or longer when packages change. Its jobs go to the other devices meanwhile.`);
  document.getElementById("legion-update-pass-row").hidden = remembered;
  setText(document.getElementById("btn-legion-update-go"), remembered ? "Install update" : "Sign and install");
  setText(document.getElementById("legion-update-status"), "");
  modal.hidden = false;
  modal.classList.add("open");
  setTimeout(() => document.getElementById(remembered ? "btn-legion-update-go" : "legion-update-pass").focus(), 30);
}

function closeLegionUpdate() {
  const modal = document.getElementById("legion-update-modal");
  if (modal) { modal.classList.remove("open"); modal.hidden = true; }
  const pass = document.getElementById("legion-update-pass");
  if (pass) pass.value = "";
}

function initLegionUpdates() {
  const hudBtn = document.getElementById("legion-hud-update");
  if (!hudBtn) return;
  hudBtn.addEventListener("click", async () => { await loadLegionUpdateInfo(); openLegionUpdate(); });
  document.getElementById("btn-legion-update-open").addEventListener("click", openLegionUpdate);
  document.getElementById("btn-legion-update-cancel").addEventListener("click", closeLegionUpdate);
  document.getElementById("legion-update-modal").addEventListener("keydown", (e) => { if (e.key === "Escape") closeLegionUpdate(); });
  const form = document.getElementById("legion-update-form");
  const status = (t, bad = false) => {
    const el = document.getElementById("legion-update-status");
    el.textContent = t;
    el.classList.toggle("is-error", bad);
  };
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const pass = document.getElementById("legion-update-pass");
    const go = document.getElementById("btn-legion-update-go");
    // (no passphrase: the server signs with its own key)
    go.disabled = true;
    status("Signing and sending… the PC installs it and restarts (about a minute; longer if packages change).");
    try {
      const r = await apiFetch("/api/v1/legion/update", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ passphrase: pass.value }),
      });
      pass.value = "";
      const data = await r.json().catch(() => ({}));
      if (!r.ok) {
        status(data.detail || "The update didn't go through.", true);
      } else {
        status(`Done: the Legion now runs worker ${data.version || ""}.`);
        setTimeout(closeLegionUpdate, 2500);
        loadLegionPanel(true);
      }
    } catch (_) {
      pass.value = "";
      status("Couldn't reach PixelBro.", true);
    } finally {
      go.disabled = false;
    }
  });
  document.getElementById("btn-legion-update-remember").addEventListener("click", async () => {
    const inp = document.getElementById("legion-update-remember-pass");
    const out = document.getElementById("legion-update-remember-status");
    const say = (t, bad = false) => { out.textContent = t; out.classList.toggle("is-error", bad); };
    if (!inp.value) return say("Enter the passphrase.", true);
    say("Checking…");
    try {
      const r = await apiFetch("/api/v1/legion/update/remember", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ passphrase: inp.value }),
      });
      inp.value = "";
      const data = await r.json().catch(() => ({}));
      if (!r.ok) return say(data.detail || "That didn't work.", true);
      say("");
      loadLegionUpdateInfo();
    } catch (_) {
      say("Couldn't reach PixelBro.", true);
    }
  });
  document.getElementById("btn-legion-update-forget").addEventListener("click", async () => {
    try { await apiFetch("/api/v1/legion/update/remember", { method: "DELETE" }); } catch (_) {}
    loadLegionUpdateInfo();
  });
  document.getElementById("btn-legion-update-key").addEventListener("click", async () => {
    const a = document.getElementById("legion-update-new");
    const b = document.getElementById("legion-update-new2");
    const out = document.getElementById("legion-update-key-status");
    const say = (t, bad = false) => { out.textContent = t; out.classList.toggle("is-error", bad); };
    if (a.value.length < 12) return say("Use at least 12 characters.", true);
    if (a.value !== b.value) return say("The two passphrases don't match.", true);
    say("Creating the update key…");
    try {
      const r = await apiFetch("/api/v1/legion/update/key", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ passphrase: a.value }),
      });
      const data = await r.json().catch(() => ({}));
      a.value = ""; b.value = "";
      if (!r.ok) return say(data.detail || "Couldn't create the key.", true);
      say("Set. Remember it: it can't be recovered.");
      loadLegionUpdateInfo();
    } catch (_) {
      say("Couldn't reach PixelBro.", true);
    }
  });
}

function renderLegionPanel(st) {
  legionState = st;
  const badge = document.getElementById("legion-badge");
  const pairBox = document.getElementById("legion-pair");
  const pairedBox = document.getElementById("legion-paired");
  if (!badge || !pairBox || !pairedBox) return;
  badge.textContent = !st.paired ? "NOT PAIRED" : !st.online ? "OFFLINE" : st.paused ? "PAUSED" : st.busy ? "WORKING" : "ONLINE";
  badge.classList.toggle("is-live", !!(st.paired && st.online && !st.paused));
  pairBox.hidden = !!st.paired;
  pairedBox.hidden = !st.paired;
  const updPanel = document.getElementById("worker-updates-panel");
  if (updPanel) updPanel.hidden = !st.paired;
  if (!st.paired) return;

  const gpu = st.gpu || {};
  const bits = [`<strong>${escapeHtml(st.name || "Legion")}</strong>`];
  if (st.online) {
    if (gpu.name) bits.push(escapeHtml(gpu.name) + (gpu.vram_total_gb ? ` · ${escapeHtml(String(gpu.vram_total_gb))}&nbsp;GB` : ""));
    if (st.paused) bits.push("paused on the PC: its jobs run on the Mac until it's resumed");
    else if (st.busy) bits.push(`busy: ${escapeHtml(String(st.busy.label || "working").toLowerCase())}`);
    else bits.push("idle and ready");
  } else {
    bits.push(escapeHtml(st.error || "not reachable") + ". Jobs run on the Mac meanwhile.");
  }
  setHtml(document.getElementById("legion-status"), `<span class="legion-dot ${st.online && !st.paused ? "is-on" : ""}"></span>${bits.join(" · ")}`);

  document.querySelectorAll("[data-legion-role]").forEach((cb) => {
    cb.checked = !!(st.roles || {})[cb.dataset.legionRole];
  });
  const priv = document.getElementById("legion-allow-private");
  if (priv) priv.checked = !!st.allow_private;

  // What's missing on the PC, per job
  const models = st.ollama_models || [];
  const has = (m) => models.includes(m) || models.includes(m.includes(":") ? m : `${m}:latest`);
  const hint = (role) => {
    if (!st.online) return "";
    if (role === "diffusion") return st.image_ready ? "" : "(not set up on the PC)";
    if (role === "music") return st.music_ready ? "" : "(ACE-Step isn't installed on the PC)";
    if (!st.ollama_ready) return "(Ollama isn't running on the PC)";
    const m = (st.models || {})[role];
    return m && !has(m) ? `(${m} isn't downloaded on the PC)` : "";
  };
  LEGION_ROLES.forEach((role) => setText(document.getElementById(`legion-hint-${role}`), hint(role)));

  document.querySelectorAll("[data-legion-model]").forEach((sel) => {
    const role = sel.dataset.legionModel;
    const current = (st.models || {})[role] || "";
    const options = [...models];
    if (current && !has(current)) options.unshift(current);
    sel.innerHTML = options.map((m) => `<option value="${escapeHtml(m)}"${m === current || m === `${current}:latest` ? " selected" : ""}>${escapeHtml(m)}${has(m) ? "" : " (not on the PC)"}</option>`).join("");
  });
}

function initLegionPanel() {
  const pairBtn = document.getElementById("btn-legion-pair");
  if (!pairBtn) return;
  const status = (id, text, bad = false) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.textContent = text;
    el.classList.toggle("is-error", bad);
  };
  pairBtn.addEventListener("click", async () => {
    const address = document.getElementById("legion-address").value.trim();
    const code = document.getElementById("legion-code").value.trim();
    if (!address || !code) return status("legion-pair-status", "Enter the PC's address and pairing code.", true);
    pairBtn.disabled = true;
    status("legion-pair-status", "Pairing…");
    try {
      const r = await apiFetch("/api/v1/legion/pair", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ address, code }) });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) return status("legion-pair-status", data.detail || "Pairing failed.", true);
      document.getElementById("legion-code").value = "";
      status("legion-pair-status", "");
      renderLegionPanel(data);
      status("legion-save-status", `Paired with ${data.name || "the PC"}.`);
    } catch (_) {
      status("legion-pair-status", "Couldn't reach PixelBro.", true);
    } finally {
      pairBtn.disabled = false;
    }
  });
  document.getElementById("btn-legion-save").addEventListener("click", async () => {
    const roles = {};
    document.querySelectorAll("[data-legion-role]").forEach((cb) => { roles[cb.dataset.legionRole] = cb.checked; });
    const models = {};
    document.querySelectorAll("[data-legion-model]").forEach((sel) => { if (sel.value) models[sel.dataset.legionModel] = sel.value; });
    const allowPrivate = document.getElementById("legion-allow-private").checked;
    status("legion-save-status", "Saving…");
    try {
      const r = await apiFetch("/api/v1/legion/preferences", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ roles, models, allow_private: allowPrivate }) });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) return status("legion-save-status", data.detail || "Couldn't save.", true);
      renderLegionPanel(data);
      status("legion-save-status", "Saved.");
    } catch (_) {
      status("legion-save-status", "Couldn't reach PixelBro.", true);
    }
  });
  document.getElementById("btn-legion-refresh").addEventListener("click", () => loadLegionPanel(true));
  document.getElementById("btn-legion-unpair").addEventListener("click", async () => {
    if (!confirm("Unpair the PC? Every job runs on the Mac again until you pair it again (with its pairing code).")) return;
    const r = await apiFetch("/api/v1/legion/unpair", { method: "POST" });
    if (r.ok) renderLegionPanel(await r.json());
  });
  // Keep the status fresh while Settings is open
  setInterval(() => {
    const tab = document.getElementById("tab-network");
    if (tab && tab.classList.contains("active-tab") && !document.hidden && legionState && legionState.paired) loadLegionPanel();
  }, 15000);
}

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
      ${mpCardButtons(t.url, t.title || "Untitled")}
      <div class="song-actions">
        ${t.lyrics ? `<details class="song-lyrics"><summary>Lyrics</summary><pre>${escapeHtml(t.lyrics)}</pre></details>` : "<span></span>"}
        <div class="song-buttons">
          ${opts.findId ? `<button type="button" class="btn-outline find-in-chat-btn" data-find-kind="music" data-find-id="${escapeHtml(opts.findId)}">Find in chat</button>` : ""}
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
          ${opts.findId ? `<button type="button" class="btn-outline find-in-chat-btn" data-find-kind="video" data-find-id="${escapeHtml(opts.findId)}">Find in chat</button>` : ""}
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
        { meta: who, deletable: videoState.canDelete, videoId: v.video_id, armed: videoState.deleteArmed === v.video_id,
          findId: v.chat_title ? v.video_id : "" }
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
        findId: t.chat_title ? t.track_id : "",
      });
    })
    .join("");
}

function removeMusicTrack(trackId) {
  musicState.tracks = musicState.tracks.filter((t) => t.track_id !== trackId);
  if (musicState.kind === "music") renderMusic();
  mpForget((u) => u.endsWith("/" + trackId));
  document.querySelectorAll("#chat-stream .song-card [data-mp-url]").forEach((el) => {
    if ((el.getAttribute("data-mp-url") || "").endsWith("/" + trackId)) {
      const card = el.closest(".song-card");
      if (card) card.outerHTML = `<div class="image-deleted-note">Song deleted from the gallery.</div>`;
    }
  });
}

const GALLERY_DESC = {
  images: "Every image PixelBro has generated in chats you can access. PixelBro looks at each new image and records what it actually shows, so you can search by content and ask about images in chat.",
  music: "Every song PixelBro has written and produced in chats you can access.",
  videos: "Every video clip PixelBro has rendered in chats you can access.",
  documents: "Documents and scripts PixelBro has written for you. Ask it to \u201cwrite a document…\u201d or \u201ccreate a script…\u201d in chat.",
  uploads: "Pictures, videos, documents and scripts you've added. PixelBro reads each one, so you can attach it to a message or simply ask about it.",
  aigen: "Things PixelBro made on his own, in his free time or because someone asked: little games you can play, songs, pictures, animated GIFs and artwork. He writes the code himself and runs it in a sandbox.",
  mindscape: "What PixelBro has learned on its own through the Elevation Protocol: one note per study session, with its sources. Only the Host and admins can see this. PixelBro draws on these notes in chats and tasks.",
};

function setGalleryKind(kind) {
  musicState.kind = kind;
  const isFiles = kind === "documents" || kind === "uploads";
  document.querySelectorAll(".gallery-kind").forEach((b) => b.classList.toggle("on", b.dataset.kind === kind));
  document.getElementById("gallery-grid").hidden = kind !== "images";
  document.getElementById("music-list").hidden = kind !== "music";
  document.getElementById("video-list").hidden = kind !== "videos";
  document.getElementById("file-list").hidden = !isFiles;
  document.getElementById("mindscape-view").hidden = kind !== "mindscape";
  document.getElementById("aigen-view").hidden = kind !== "aigen";
  document.getElementById("upload-drop").hidden = kind !== "uploads";
  document.getElementById("gallery-vision-badge").hidden = kind !== "images";
  const desc = document.getElementById("gallery-desc");
  if (desc) desc.textContent = GALLERY_DESC[kind] || "";
  const search = document.getElementById("gallery-search");
  if (search) {
    search.placeholder =
      kind === "music" ? "Search titles, styles and lyrics…"
      : kind === "videos" ? "Search titles and scene prompts…"
      : isFiles ? "Search file names and descriptions…"
      : kind === "mindscape" ? "Search notes, topics and sources…"
      : kind === "aigen" ? "Search titles, ideas and PixelBro's notes…"
      : "Search prompts, descriptions and tags…";
  }
  if (kind === "music") loadMusic();
  else if (kind === "videos") loadVideos();
  else if (isFiles) loadLibrary();
  else if (kind === "mindscape") loadMindscape();
  else if (kind === "aigen") loadAiGen();
  else loadGallery();
}

function initMusicControls() {
  document.querySelectorAll(".gallery-kind").forEach((b) => b.addEventListener("click", () => setGalleryKind(b.dataset.kind)));
  const search = document.getElementById("gallery-search");
  if (search) {
    search.addEventListener("input", () => {
      if (musicState.kind === "music") renderMusic();
      else if (musicState.kind === "videos") renderVideos();
      else if (musicState.kind === "documents" || musicState.kind === "uploads") renderLibrary();
      else if (musicState.kind === "mindscape") renderMindscape();
      else if (musicState.kind === "aigen") renderAiGen();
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

/* ==================== FILE LIBRARY: Documents (PixelBro wrote them) & Uploads (people added them) ==================== */
const libraryState = { files: [], deleteArmed: null };
// Files picked in the composer: { key, name, status: "uploading" | "ready" | "error", pct, file, error }
const pendingAttachments = [];
const MEDIA_ICON = { image: "🖼️", video: "🎞️", document: "📄", script: "📜" };

function formatBytes(n) {
  if (!n) return "0 KB";
  if (n < 1024 * 1024) return `${Math.max(1, Math.round(n / 1024))} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}

async function loadLibrary() {
  const list = document.getElementById("file-list");
  try {
    const r = await apiFetch("/api/v1/library");
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    libraryState.files = (await r.json()).files || [];
  } catch (e) {
    if (list) list.innerHTML = `<div class="gallery-empty">Could not load files (${escapeHtml(e.message)}).</div>`;
    return;
  }
  renderLibrary();
}

function fileThumbHtml(f) {
  if (f.media === "image") return `<img class="file-thumb" src="${escapeHtml(f.url)}" alt="" loading="lazy" />`;
  if (f.media === "video" && f.poster_url) return `<span class="file-thumb file-thumb-video"><img src="${escapeHtml(f.poster_url)}" alt="" loading="lazy" data-remove-on-error /><span>▶</span></span>`;
  const ext = (f.filename || "").split(".").pop().slice(0, 4).toUpperCase();
  return `<span class="file-thumb file-thumb-${escapeHtml(f.media)}"><span class="file-thumb-icon">${MEDIA_ICON[f.media] || "📄"}</span><span class="file-thumb-ext">${escapeHtml(ext)}</span></span>`;
}

function fileCardHtml(f, opts = {}) {
  const status =
    f.status === "processing" ? `<span class="state-chip state-info">Reading…</span>`
    : f.status === "error" ? `<span class="state-chip state-bad" title="${escapeHtml(f.error || "")}">Couldn't read</span>`
    : "";
  const meta = [MEDIA_ICON[f.media] ? (f.media.charAt(0).toUpperCase() + f.media.slice(1)) : "", formatBytes(f.size_bytes), f.created_at ? formatGalleryDate(f.created_at) : ""]
    .filter(Boolean).join(" · ");
  const desc = !opts.compact && f.description ? `<div class="file-card-desc">${escapeHtml(f.description)}</div>` : "";
  return `
    <button type="button" class="file-card${opts.compact ? " compact" : ""}" data-open-file="${escapeHtml(f.file_id)}">
      ${fileThumbHtml(f)}
      <span class="file-card-main">
        <span class="file-card-name">${escapeHtml(f.filename)}</span>
        <span class="file-card-meta">${escapeHtml(meta)} ${status}</span>
        ${desc}
      </span>
    </button>`;
}

function attachmentChipsHtml(list) {
  return `<div class="msg-attachments">${list
    .map((a) => `<button type="button" class="attach-chip" data-open-file="${escapeHtml(a.file_id)}">${MEDIA_ICON[a.media] || "📎"} ${escapeHtml(a.filename)}</button>`)
    .join("")}</div>`;
}

function renderLibrary() {
  const list = document.getElementById("file-list");
  const kind = musicState.kind;
  if (!list || (kind !== "documents" && kind !== "uploads")) return;
  const source = kind === "documents" ? "pixelbro" : "upload";
  const all = libraryState.files.filter((f) => f.source === source);
  const badge = document.getElementById("gallery-count-badge");
  if (badge) badge.textContent = `${all.length} ${kind === "documents" ? "DOCUMENT" : "FILE"}${all.length === 1 ? "" : "S"}`;
  const q = (galleryState.query || "").toLowerCase();
  const shown = all.filter((f) => !q || [f.filename, f.description].join(" ").toLowerCase().includes(q));
  if (!all.length) {
    list.innerHTML = `<div class="gallery-empty">${
      kind === "documents"
        ? "No documents yet. Ask PixelBro to \u201cwrite a document about…\u201d or \u201ccreate a Python script that…\u201d and it saves the file here."
        : "Nothing uploaded yet. Add files with Upload files above, or the paperclip next to the chat box."
    }</div>`;
    return;
  }
  list.innerHTML = shown.length ? shown.map((f) => fileCardHtml(f)).join("") : `<div class="gallery-empty">No files match \u201c${escapeHtml(galleryState.query)}\u201d.</div>`;
}

// Upload with progress (fetch can't report upload progress)
function uploadFile(file, onProgress) {
  return new Promise((resolve, reject) => {
    const form = new FormData();
    form.append("file", file);
    form.append("chat_id", activeChatId || "");
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/v1/uploads");
    xhr.withCredentials = true;
    const seal = localStorage.getItem("pixelbro_gate_seal");
    if (seal) xhr.setRequestHeader("X-PixelBro-Gate-Seal", seal);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable && onProgress) onProgress(Math.round((e.loaded / e.total) * 100));
    };
    xhr.onload = () => {
      let data = {};
      try {
        data = JSON.parse(xhr.responseText);
      } catch (_) {}
      if (xhr.status >= 200 && xhr.status < 300 && data.file) resolve(data.file);
      else reject(new Error(typeof data.detail === "string" ? data.detail : `HTTP ${xhr.status}`));
    };
    xhr.onerror = () => reject(new Error("The upload was interrupted."));
    xhr.send(form);
  });
}

async function uploadToLibrary(fileList) {
  const files = [...fileList];
  for (const file of files) {
    setUploadStatus(`Uploading ${file.name}…`);
    try {
      await uploadFile(file, (pct) => setUploadStatus(`Uploading ${file.name}… ${pct}%`));
      setUploadStatus(`${file.name} uploaded. PixelBro is reading it.`);
    } catch (e) {
      setUploadStatus(`${file.name}: ${e.message}`, true);
    }
  }
  loadLibrary();
}

function setUploadStatus(text, bad = false) {
  const drop = document.getElementById("upload-drop");
  if (!drop) return;
  let el = drop.querySelector(".upload-status");
  if (!el) {
    el = document.createElement("div");
    el.className = "upload-status";
    drop.appendChild(el);
  }
  el.textContent = text;
  el.classList.toggle("bad", bad);
}

// ---- Composer attachments
function renderAttachTray() {
  const tray = document.getElementById("attach-tray");
  if (!tray) return;
  tray.hidden = !pendingAttachments.length;
  tray.innerHTML = pendingAttachments
    .map((a) => {
      const state = a.status === "uploading" ? `${a.pct || 0}%` : a.status === "error" ? escapeHtml(a.error || "Failed") : "";
      const icon = a.file ? MEDIA_ICON[a.file.media] || "📎" : "📎";
      return `<span class="attach-chip pending ${a.status}" title="${escapeHtml(a.error || a.name)}">${icon} <span class="attach-name">${escapeHtml(a.name)}</span>${
        state ? `<span class="attach-state">${state}</span>` : ""
      }<button type="button" class="attach-remove" data-remove-attachment="${a.key}" aria-label="Remove ${escapeHtml(a.name)}">✕</button></span>`;
    })
    .join("");
}

function flashAttachTray(text) {
  const tray = document.getElementById("attach-tray");
  if (!tray) return;
  tray.hidden = false;
  tray.dataset.note = text;
  tray.classList.add("has-note");
  setTimeout(() => tray.classList.remove("has-note"), 2500);
}

async function attachFiles(fileList, existing = []) {
  existing.forEach((f) => {
    if (!pendingAttachments.some((a) => a.file && a.file.file_id === f.file_id)) {
      pendingAttachments.push({ key: `k${Date.now()}${Math.random()}`.replace(".", ""), name: f.filename, status: "ready", file: f });
    }
  });
  const uploads = [...(fileList || [])].slice(0, Math.max(0, 8 - pendingAttachments.length)).map((file) => {
    const item = { key: `k${Date.now()}${Math.random()}`.replace(".", ""), name: file.name, status: "uploading", pct: 0 };
    pendingAttachments.push(item);
    return [item, file];
  });
  renderAttachTray();
  await Promise.all(
    uploads.map(async ([item, file]) => {
      try {
        item.file = await uploadFile(file, (pct) => {
          item.pct = pct;
          renderAttachTray();
        });
        item.status = "ready";
      } catch (e) {
        item.status = "error";
        item.error = e.message;
      }
      renderAttachTray();
    })
  );
}

// ---- Viewer
let fileViewerId = null;

// Opens the shared viewer sheet (files and Mindscape notes) in its loading state; returns its body element
function openViewerShell() {
  const viewer = document.getElementById("file-viewer");
  const body = document.getElementById("file-viewer-body");
  if (!viewer || !body) return null;
  document.getElementById("file-viewer-title").textContent = "Loading…";
  document.getElementById("file-viewer-meta").textContent = "";
  document.getElementById("file-viewer-foot").innerHTML = "";
  body.innerHTML = "";
  viewer.hidden = false;
  document.getElementById("file-viewer-backdrop").hidden = false;
  return body;
}

async function openFileViewer(fileId) {
  const body = openViewerShell();
  if (!body) return;
  fileViewerId = fileId;
  mindscapeState.viewerId = null;
  libraryState.deleteArmed = null;
  let data;
  try {
    const r = await apiFetch(`/api/v1/library/${encodeURIComponent(fileId)}`);
    if (!r.ok) throw new Error(r.status === 404 ? "This file was deleted or isn't yours to open." : `HTTP ${r.status}`);
    data = await r.json();
  } catch (e) {
    document.getElementById("file-viewer-title").textContent = "Can't open this file";
    body.innerHTML = `<div class="gallery-empty">${escapeHtml(e.message)}</div>`;
    return;
  }
  if (fileViewerId !== fileId) return;
  const f = data.file;
  document.getElementById("file-viewer-title").textContent = f.filename;
  document.getElementById("file-viewer-meta").textContent = [
    f.source === "pixelbro" ? "Written by PixelBro" : "Uploaded",
    formatBytes(f.size_bytes),
    f.duration_sec ? `${Math.round(f.duration_sec)} s` : "",
    formatGalleryDate(f.created_at),
  ].filter(Boolean).join(" · ");
  const descHtml = f.description ? `<div class="file-viewer-desc"><strong>What PixelBro sees:</strong> ${escapeHtml(f.description)}</div>` : "";
  const errHtml = f.status === "error" ? `<div class="file-viewer-desc bad">${escapeHtml(f.error || "PixelBro couldn't read this file.")}</div>` : "";
  if (f.media === "image") body.innerHTML = `<img class="file-viewer-img" src="${escapeHtml(f.url)}" alt="${escapeHtml(f.filename)}" />${descHtml}${errHtml}`;
  else if (f.media === "video")
    body.innerHTML = `<video class="file-viewer-video" src="${escapeHtml(f.url)}" ${f.poster_url ? `poster="${escapeHtml(f.poster_url)}"` : ""} controls playsinline preload="metadata"></video>${descHtml}${errHtml}`;
  else {
    const isMd = /\.(md|markdown)$/i.test(f.filename);
    const text = data.text || "";
    body.innerHTML = errHtml + (text
      ? isMd ? `<div class="file-viewer-doc msg-body">${formatMarkdownLite(text)}</div>` : `<pre class="file-viewer-code">${escapeHtml(text)}</pre>`
      : f.status === "processing" ? `<div class="gallery-empty">PixelBro is still reading this file.</div>` : "");
  }
  renderFileViewerFoot(f);
}

function renderFileViewerFoot(f) {
  const foot = document.getElementById("file-viewer-foot");
  if (!foot) return;
  const armed = libraryState.deleteArmed === f.file_id;
  foot.innerHTML = `
    <button type="button" class="btn-outline btn-danger" data-delete-file="${escapeHtml(f.file_id)}">${armed ? "Tap again to delete" : "Delete"}</button>
    <span class="file-viewer-spacer"></span>
    <a class="btn-outline" href="${escapeHtml(f.url)}?download=1" download="${escapeHtml(f.filename)}">Download</a>
    <button type="button" class="btn-crimson" data-ask-file="${escapeHtml(f.file_id)}">Ask about it</button>`;
  foot.dataset.file = JSON.stringify(f);
}

function closeFileViewer() {
  fileViewerId = null;
  const v = document.getElementById("file-viewer");
  if (v) {
    v.querySelectorAll("video").forEach((el) => el.pause());
    v.hidden = true;
  }
  const b = document.getElementById("file-viewer-backdrop");
  if (b) b.hidden = true;
}

function initFileLibrary() {
  document.addEventListener("click", async (e) => {
    const open = e.target.closest("[data-open-file]");
    if (open) {
      openFileViewer(open.dataset.openFile);
      return;
    }
    const rm = e.target.closest("[data-remove-attachment]");
    if (rm) {
      const i = pendingAttachments.findIndex((a) => a.key === rm.dataset.removeAttachment);
      if (i >= 0) pendingAttachments.splice(i, 1);
      renderAttachTray();
      return;
    }
    const ask = e.target.closest("[data-ask-file]");
    if (ask) {
      const f = JSON.parse(document.getElementById("file-viewer-foot").dataset.file || "{}");
      closeFileViewer();
      switchTab("tab-command");
      attachFiles([], [f]);
      const input = document.getElementById("prompt-input");
      if (input) {
        input.placeholder = `Ask about ${f.filename}…`;
        input.focus();
      }
      return;
    }
    const del = e.target.closest("[data-delete-file]");
    if (del) {
      const id = del.dataset.deleteFile;
      const f = JSON.parse(document.getElementById("file-viewer-foot").dataset.file || "{}");
      if (libraryState.deleteArmed !== id) {
        libraryState.deleteArmed = id;
        renderFileViewerFoot(f);
        setTimeout(() => {
          if (libraryState.deleteArmed === id) {
            libraryState.deleteArmed = null;
            if (fileViewerId === id) renderFileViewerFoot(f);
          }
        }, 4000);
        return;
      }
      libraryState.deleteArmed = null;
      const r = await apiFetch(`/api/v1/library/${encodeURIComponent(id)}`, { method: "DELETE" });
      if (r.ok) {
        closeFileViewer();
        libraryState.files = libraryState.files.filter((x) => x.file_id !== id);
        renderLibrary();
      }
    }
  });
  document.getElementById("file-viewer-close")?.addEventListener("click", closeFileViewer);
  document.getElementById("file-viewer-backdrop")?.addEventListener("click", closeFileViewer);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && fileViewerId) closeFileViewer();
  });

  // Composer paperclip
  const attachInput = document.getElementById("attach-input");
  document.getElementById("btn-attach")?.addEventListener("click", () => attachInput && attachInput.click());
  attachInput?.addEventListener("change", () => {
    attachFiles(attachInput.files);
    attachInput.value = "";
  });
  // Gallery › Uploads
  const uploadInput = document.getElementById("upload-input");
  document.getElementById("btn-upload")?.addEventListener("click", () => uploadInput && uploadInput.click());
  uploadInput?.addEventListener("change", () => {
    uploadToLibrary(uploadInput.files);
    uploadInput.value = "";
  });
  // Drag and drop: onto the Uploads view, or onto the chat to attach
  const dropTargets = [
    [document.getElementById("upload-drop"), (files) => uploadToLibrary(files)],
    [document.getElementById("tab-command"), (files) => attachFiles(files)],
  ];
  dropTargets.forEach(([el, handler]) => {
    if (!el) return;
    el.addEventListener("dragover", (e) => {
      if (![...(e.dataTransfer?.types || [])].includes("Files")) return;
      e.preventDefault();
      el.classList.add("is-dragover");
    });
    el.addEventListener("dragleave", () => el.classList.remove("is-dragover"));
    el.addEventListener("drop", (e) => {
      el.classList.remove("is-dragover");
      if (!e.dataTransfer?.files?.length) return;
      e.preventDefault();
      handler(e.dataTransfer.files);
    });
  });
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
      ? "The chat model can see images."
      : `The chat model (${v.model_id || "none"}) can't read images. Choose a vision model such as gemma3 for Chat on the Models tab.`;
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
  analyzeBtn.title = galleryState.vision.available ? "" : "The chat model can't read images.";

  const findBtn = document.getElementById("btn-lightbox-find");
  if (findBtn) {
    findBtn.hidden = !img.chat_title;
    findBtn.dataset.findKind = "image";
    findBtn.dataset.findId = img.image_id;
  }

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

// Markdown for model replies: fenced code, headings, rules, tables, lists, quotes and inline styles.
// Everything is HTML-escaped first; only http(s) links become anchors. An unclosed fence (mid-stream)
// renders as code to the end so streaming text doesn't jump around.
function mdInline(raw) {
  const codes = [];
  let s = escapeHtml(raw).replace(/`([^`\n]+)`/g, (_, c) => `\u0000${codes.push(c) - 1}\u0000`);
  s = s
    .replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
    .replace(/\*\*(?!\s)([^*\n]+?)\*\*/g, "<strong>$1</strong>")
    .replace(/__(?!\s)([^_\n]+?)__/g, "<strong>$1</strong>")
    .replace(/(^|[^\w*])\*(?![\s*])([^*\n]+?)\*(?![\w*])/g, "$1<em>$2</em>")
    .replace(/(^|[^\w])_(?![\s_])([^_\n]+?)_(?!\w)/g, "$1<em>$2</em>")
    .replace(/~~(?!\s)([^~\n]+?)~~/g, "<del>$1</del>");
  return s.replace(/\u0000(\d+)\u0000/g, (_, i) => `<code>${codes[i]}</code>`);
}

function mdTableCells(line) {
  let t = line.trim();
  if (t.startsWith("|")) t = t.slice(1);
  if (t.endsWith("|")) t = t.slice(0, -1);
  return t.split("|").map((c) => c.trim());
}

function mdBlocks(src) {
  const lines = src.split("\n");
  const out = [];
  const isRule = (l) => /^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(l);
  const isTableSep = (l) => /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/.test(l) && l.includes("-");
  const isList = (l) => /^\s*([-*+]|\d+[.)])\s+/.test(l);
  const isBlockStart = (l, next) =>
    /^\s{0,3}#{1,6}\s/.test(l) || isRule(l) || /^\s*>/.test(l) || isList(l) || (l.includes("|") && next !== undefined && isTableSep(next));
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    const h = line.match(/^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/);
    if (h) {
      const level = Math.min(5, Math.max(3, h[1].length + 1));  // # / ## -> h3, ### -> h4, deeper -> h5
      out.push(`<h${level} class="md-h">${mdInline(h[2])}</h${level}>`);
      i++; continue;
    }
    if (isRule(line)) { out.push('<hr class="md-hr">'); i++; continue; }
    if (line.includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1])) {
      const aligns = mdTableCells(lines[i + 1]).map((c) => (c.startsWith(":") && c.endsWith(":") ? "center" : c.endsWith(":") ? "right" : ""));
      const cell = (tag, c, k) => `<${tag}${aligns[k] ? ` style="text-align:${aligns[k]}"` : ""}>${mdInline(c)}</${tag}>`;
      const head = mdTableCells(line).map((c, k) => cell("th", c, k)).join("");
      const rows = [];
      i += 2;
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) {
        rows.push(`<tr>${mdTableCells(lines[i]).map((c, k) => cell("td", c, k)).join("")}</tr>`);
        i++;
      }
      out.push(`<div class="md-table-wrap"><table class="md-table"><thead><tr>${head}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`);
      continue;
    }
    if (/^\s*>/.test(line)) {
      const quoted = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) quoted.push(lines[i++].replace(/^\s*>\s?/, ""));
      out.push(`<blockquote class="md-quote">${mdBlocks(quoted.join("\n"))}</blockquote>`);
      continue;
    }
    if (isList(line)) {
      // Nested lists by indentation: a deeper item opens a sub-list, a shallower one closes it
      const stack = [];
      let html = "";
      while (i < lines.length && (isList(lines[i]) || (lines[i].trim() && /^\s{2,}/.test(lines[i]) && stack.length))) {
        const m = lines[i].match(/^(\s*)([-*+]|\d+[.)])\s+(.*)$/);
        if (!m) { html += `<br>${mdInline(lines[i].trim())}`; i++; continue; }
        const indent = m[1].replace(/\t/g, "    ").length;
        const tag = /\d/.test(m[2]) ? "ol" : "ul";
        while (stack.length && indent < stack[stack.length - 1].indent) html += `</li></${stack.pop().tag}>`;
        const top = stack[stack.length - 1];
        if (!top || indent > top.indent) {
          const start = tag === "ol" && parseInt(m[2], 10) > 1 ? ` start="${parseInt(m[2], 10)}"` : "";
          html += `<${tag} class="md-list"${start}>`;
          stack.push({ indent, tag });
        } else {
          html += "</li>";
        }
        html += `<li>${mdInline(m[3])}`;
        i++;
      }
      while (stack.length) html += `</li></${stack.pop().tag}>`;
      out.push(html);
      continue;
    }
    const para = [];
    while (i < lines.length && lines[i].trim() && !(para.length && isBlockStart(lines[i], lines[i + 1]))) para.push(lines[i++]);
    out.push(`<p>${para.map(mdInline).join("<br>")}</p>`);
  }
  return out.join("");
}

// Older failure replies were saved with the main model's translated prompt appended; show only the answer
function stripBackendDetails(text) {
  return String(text || "").replace(/\s*\*\*Translated Prompt Prepared by Main Model:\*\*[\s\S]*$/, "");
}

function formatMarkdownLite(text) {
  const src = String(text || "").replace(/\r\n?/g, "\n");
  const parts = [];
  const fence = /```([\w+-]*)[^\n]*\n?([\s\S]*?)(?:```|$)/g;
  let last = 0, m;
  while ((m = fence.exec(src))) {
    if (m.index > last) parts.push(mdBlocks(src.slice(last, m.index)));
    parts.push(`<pre><code>${escapeHtml(m[2].replace(/\n$/, ""))}</code></pre>`);
    last = fence.lastIndex;
    if (m[0].length === 0) break;
  }
  if (last < src.length) parts.push(mdBlocks(src.slice(last)));
  return parts.join("");
}

/* ==================== ELEVATION PROTOCOL (Settings) & MINDSCAPE (Gallery) ==================== */
const elevationState = { data: null, log: [], logRun: "", openRuns: new Set(), wasRunning: false };
const mindscapeState = { entries: [], sources: [], stats: null, view: "notes", forgetArmed: null, viewerId: null };

const ELEV_MODE_HINT = {
  topics: "Each session takes the topic it studied least recently and digs into something it hasn't covered yet.",
  mix: "Sessions alternate between your topics and something new it discovers on its own.",
  discovery: "Each session picks something interesting from Wikipedia's featured articles, “Did you know” facts and random articles.",
};
const ELEV_RUN_STATUS = {
  learned: ["Learned", "state-ok"],
  nothing_new: ["Nothing new", "state-info"],
  failed: ["Didn't finish", "state-bad"],
  stopped: ["Stopped", "state-info"],
  running: ["Researching", "state-info"],
  skipped: ["Skipped", "state-info"],
};
const MS_SOURCE_STATUS = {
  read: ["Read", "state-ok"],
  robots: ["robots.txt", "state-info"],
  closed: ["Closed to bots", "state-info"],
  optout: ["AI opt-out", "state-info"],
  blocked: ["Blocked", "state-bad"],
  gone: ["Gone", "state-info"],
  http: ["Error", "state-bad"],
  network: ["Unreachable", "state-info"],
  thin: ["Too short", "state-info"],
  offtopic: ["Off topic", "state-info"],
  duplicate: ["Duplicate", "state-info"],
  skipped: ["Skipped", "state-info"],
  too_large: ["Too large", "state-info"],
  unsupported: ["Unsupported", "state-info"],
};

function canAdminNow() {
  return Boolean(sessionCtx && (sessionCtx.is_host || sessionCtx.can_access_admin));
}

function formatWhen(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  const now = new Date();
  const time = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  const startOf = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((startOf(d) - startOf(now)) / 86400000);
  if (days === 0) return `today at ${time}`;
  if (days === 1) return `tomorrow at ${time}`;
  if (days === -1) return `yesterday at ${time}`;
  return `${d.toLocaleDateString([], { month: "short", day: "numeric" })} at ${time}`;
}

function setElevStatus(msg, isErr) {
  const el = document.getElementById("elev-status");
  if (!el) return;
  el.textContent = msg || "";
  el.classList.toggle("is-error", Boolean(isErr));
  clearTimeout(setElevStatus._t);
  if (msg && !isErr) setElevStatus._t = setTimeout(() => { if (el.textContent === msg) el.textContent = ""; }, 3500);
}

async function loadElevationPanel() {
  if (!canAdminNow()) return;
  try {
    const r = await apiFetch("/api/v1/elevation");
    if (!r.ok) return;
    elevationState.data = await r.json();
    elevationState.wasRunning = Boolean(elevationState.data.status && elevationState.data.status.running);
    renderElevationPanel();
  } catch (e) {}
}

async function saveElevation(patch, okMsg = "Saved.") {
  setElevStatus("Saving…");
  let r;
  let data = {};
  try {
    r = await apiFetch("/api/v1/elevation", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
    data = await r.json().catch(() => ({}));
  } catch (e) {
    setElevStatus("Couldn't reach PixelBro.", true);
    return false;
  }
  if (!r.ok) {
    setElevStatus(typeof data.detail === "string" ? data.detail : "Couldn't save that.", true);
    renderElevationPanel();
    return false;
  }
  elevationState.data = data;
  renderElevationPanel();
  setElevStatus(okMsg);
  return true;
}

function elevTopicsHtml(topics) {
  if (!topics.length) {
    return `<div class="elev-empty">No topics yet. Add anything you'd like PixelBro to dig into: a hobby, a subject, a question you keep wondering about.</div>`;
  }
  return topics
    .map((t) => {
      const meta = t.notes ? `${t.notes} note${t.notes === 1 ? "" : "s"} · last ${formatWhen(t.last)}` : "Not studied yet";
      return `
      <div class="elev-topic">
        <span class="elev-topic-main">
          <span class="elev-topic-text">${escapeHtml(t.text)}</span>
          <span class="elev-topic-meta">${escapeHtml(meta)}</span>
        </span>
        <button type="button" class="elev-topic-remove" data-elev-remove="${escapeHtml(t.id)}" aria-label="Remove ${escapeHtml(t.text)}" title="Remove">✕</button>
      </div>`;
    })
    .join("");
}

function elevRunsHtml(runs) {
  if (!runs.length) return `<div class="elev-empty">No sessions yet. Press Research now to watch the first one.</div>`;
  return runs
    .map((r) => {
      const [label, cls] = ELEV_RUN_STATUS[r.status] || [r.status, "state-info"];
      const live = (elevationState.data && elevationState.data.status) || {};
      const what = r.topic || (live.running && live.run_id === r.run_id && live.topic) || (r.mode === "discovery" ? "Discovery" : "Your topics");
      const detail = r.status === "learned" ? `“${r.detail}”` : r.detail || (r.status === "running" ? "In progress…" : "");
      const log = (r.log || [])
        .map((l) => `<li><time>${escapeHtml(new Date(l.t * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit", second: "2-digit" }))}</time><span>${escapeHtml(l.text)}</span></li>`)
        .join("");
      const open = elevationState.openRuns.has(r.run_id) ? " open" : "";
      return `
      <details class="elev-run" data-run="${escapeHtml(r.run_id)}"${open}>
        <summary>
          <span class="state-chip ${cls}">${escapeHtml(label)}</span>
          <span class="elev-run-main">
            <span class="elev-run-topic">${escapeHtml(what)}</span>
            <span class="elev-run-detail">${escapeHtml(detail)}</span>
          </span>
          <span class="elev-run-when">${escapeHtml(formatWhen(r.started_at))}${r.trigger === "manual" ? " · by hand" : ""}</span>
        </summary>
        <ol class="elev-run-log">${log || "<li><span>No activity recorded.</span></li>"}</ol>
        ${r.entry_id ? `<button type="button" class="btn-outline elev-run-open" data-open-note="${escapeHtml(r.entry_id)}">Open the note</button>` : ""}
      </details>`;
    })
    .join("");
}

function renderElevationLive() {
  const d = elevationState.data;
  const el = document.getElementById("elev-live");
  if (!d || !el) return;
  const st = d.status || {};
  const next = document.getElementById("elev-next");
  if (next) next.textContent = d.settings.enabled ? (st.next_run_at ? `Next session ${formatWhen(st.next_run_at)}` : "") : "Off: PixelBro won't study on its own.";
  if (st.running) {
    const log = elevationState.logRun === st.run_id ? elevationState.log.slice(-3) : [];
    el.innerHTML = `
      <div class="elev-live-box is-running">
        <span class="elev-spinner" aria-hidden="true"></span>
        <div class="elev-live-text">
          <div class="elev-live-step">${escapeHtml(st.step || "Researching…")}</div>
          ${st.question && !(st.step || "").includes(st.question) ? `<div class="elev-live-sub">${escapeHtml(st.question)}</div>` : ""}
          ${log.length ? `<ul class="elev-live-log">${log.map((l) => `<li>${escapeHtml(l)}</li>`).join("")}</ul>` : ""}
        </div>
      </div>`;
  } else if (st.last_run && st.last_run.status === "learned" && st.last_run.entry_id) {
    el.innerHTML = `
      <div class="elev-live-box">
        <span class="elev-live-icon" aria-hidden="true">✦</span>
        <div class="elev-live-text">
          <div class="elev-live-step">Last learned: <button type="button" class="link-btn elev-live-link" data-open-note="${escapeHtml(st.last_run.entry_id)}">${escapeHtml(st.last_run.detail)}</button></div>
          <div class="elev-live-sub">${escapeHtml(formatWhen(st.last_run.finished_at || st.last_run.started_at))}${st.last_run.topic ? ` · ${escapeHtml(st.last_run.topic)}` : ""}</div>
        </div>
      </div>`;
  } else {
    el.innerHTML = "";
  }
  const run = document.getElementById("btn-elev-run");
  if (run) {
    run.textContent = st.running ? "Stop" : "Research now";
    run.classList.toggle("btn-crimson", !st.running);
    run.classList.toggle("btn-outline", Boolean(st.running));
  }
  const badge = document.getElementById("elev-badge");
  if (badge) {
    badge.textContent = st.running ? "RESEARCHING" : d.settings.enabled ? "ON" : "OFF";
    badge.classList.toggle("badge-ok", Boolean(st.running || d.settings.enabled));
  }
}

function renderElevationPanel() {
  const d = elevationState.data;
  if (!d) return;
  const s = d.settings;
  const active = document.activeElement;
  const en = document.getElementById("elev-enabled");
  if (en) en.checked = Boolean(s.enabled);
  const t1 = document.getElementById("elev-time-1");
  const t2 = document.getElementById("elev-time-2");
  if (t1 && active !== t1) t1.value = s.times[0] || "09:00";
  if (t2 && active !== t2) t2.value = s.times[1] || "21:00";
  document.querySelectorAll("[data-elev-mode]").forEach((b) => {
    const on = b.dataset.elevMode === s.mode;
    b.classList.toggle("is-selected", on);
    b.setAttribute("aria-checked", on ? "true" : "false");
  });
  const hint = document.getElementById("elev-mode-hint");
  if (hint) {
    hint.textContent =
      (ELEV_MODE_HINT[s.mode] || "") +
      (s.mode !== "discovery" && !s.topics.length ? " No topics yet, so sessions use Discovery until you add one." : "");
  }
  const topics = document.getElementById("elev-topics");
  if (topics) topics.innerHTML = elevTopicsHtml(s.topics);
  const model = document.getElementById("elev-model");
  if (model) {
    const opts = [`<option value="">Automatic (${escapeHtml(d.auto_model || "best available")})</option>`]
      .concat((d.models || []).map((m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`));
    if (s.model && !(d.models || []).includes(s.model)) opts.push(`<option value="${escapeHtml(s.model)}">${escapeHtml(s.model)} (not installed)</option>`);
    model.innerHTML = opts.join("");
    model.value = s.model || "";
  }
  const share = document.getElementById("elev-share");
  if (share) share.value = s.share;
  const ua = document.getElementById("elev-ua");
  if (ua) ua.textContent = d.user_agent || "";
  const contact = document.getElementById("elev-contact");
  if (contact && active !== contact) contact.value = s.contact || "";
  const mkey = document.getElementById("elev-mkey");
  if (mkey && active !== mkey) {
    mkey.value = "";
    mkey.placeholder = s.has_marginalia_key ? "Key saved (paste a new one to replace it)" : "Paste a key";
  }
  const clear = document.getElementById("btn-elev-mkey-clear");
  if (clear) clear.hidden = !s.has_marginalia_key;
  const stats = document.getElementById("elev-stats");
  if (stats && d.stats) {
    stats.textContent = `${d.stats.notes} note${d.stats.notes === 1 ? "" : "s"} · ${d.stats.sources_read} pages read · ${d.stats.sources_skipped} skipped`;
  }
  const runs = document.getElementById("elev-runs");
  if (runs) {
    runs.innerHTML = elevRunsHtml(d.runs || []);
    delete runs.dataset.topicShown;
  }
  renderElevationLive();
}

function handleElevationEvent(type, data) {
  if (type === "elevation_status") {
    if (!elevationState.data) return;
    const wasRunning = elevationState.wasRunning;
    elevationState.data.status = data || {};
    elevationState.wasRunning = Boolean(data && data.running);
    if (data && data.running && data.run_id !== elevationState.logRun) {
      elevationState.logRun = data.run_id;
      elevationState.log = [];
    }
    // A session started or finished: the activity list, stats and topics changed too
    if (wasRunning !== elevationState.wasRunning) loadElevationPanel();
    else {
      renderElevationLive();
      const runs = document.getElementById("elev-runs");
      if (runs && data && data.running && data.topic && !runs.dataset.topicShown) {
        runs.innerHTML = elevRunsHtml(elevationState.data.runs || []);
        runs.dataset.topicShown = data.run_id;
      }
    }
  } else if (type === "elevation_log") {
    if (data && data.run_id && data.run_id === elevationState.logRun) {
      elevationState.log.push(data.text || "");
      elevationState.log = elevationState.log.slice(-6);
      renderElevationLive();
    }
  } else if (type === "mindscape_updated") {
    if (elevationState.data) loadElevationPanel();
    if (musicState.kind === "mindscape") loadMindscape();
    if (data && data.deleted && mindscapeState.viewerId === data.deleted) closeFileViewer();
  }
}

function initElevationPanel() {
  const en = document.getElementById("elev-enabled");
  if (!en) return;
  en.addEventListener("change", () => saveElevation({ enabled: en.checked }, en.checked ? "On: PixelBro will study twice a day." : "Off."));
  const times = () => [document.getElementById("elev-time-1").value, document.getElementById("elev-time-2").value];
  ["elev-time-1", "elev-time-2"].forEach((id) =>
    document.getElementById(id).addEventListener("change", () => {
      const [a, b] = times();
      if (a && b) saveElevation({ times: [a, b] }, "Times saved.");
    })
  );
  document.querySelectorAll("[data-elev-mode]").forEach((b) =>
    b.addEventListener("click", () => {
      if (elevationState.data && elevationState.data.settings.mode === b.dataset.elevMode) return;
      saveElevation({ mode: b.dataset.elevMode });
    })
  );
  const currentTopics = () => ((elevationState.data && elevationState.data.settings.topics) || []).map((t) => t.text);
  document.getElementById("elev-topic-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = document.getElementById("elev-topic-input");
    const text = input.value.trim();
    if (text.length < 2) return;
    if (currentTopics().some((t) => t.toLowerCase() === text.toLowerCase())) {
      setElevStatus("That topic is already on the list.", true);
      return;
    }
    if (await saveElevation({ topics: [...currentTopics(), text] }, "Topic added.")) input.value = "";
  });
  document.getElementById("elev-topics").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-elev-remove]");
    if (!btn || !elevationState.data) return;
    const keep = elevationState.data.settings.topics.filter((t) => t.id !== btn.dataset.elevRemove).map((t) => t.text);
    saveElevation({ topics: keep }, "Topic removed. What PixelBro learned about it stays in the Mindscape.");
  });
  document.getElementById("elev-model").addEventListener("change", (e) => saveElevation({ model: e.target.value }, "Research model saved."));
  document.getElementById("elev-share").addEventListener("change", (e) => saveElevation({ share: e.target.value }));
  document.getElementById("elev-contact").addEventListener("change", (e) => saveElevation({ contact: e.target.value.trim() }, "Contact saved."));
  document.getElementById("elev-mkey").addEventListener("change", (e) => {
    const key = e.target.value.trim();
    if (key) saveElevation({ marginalia_key: key }, "Marginalia key saved.");
  });
  document.getElementById("btn-elev-mkey-clear").addEventListener("click", () => saveElevation({ marginalia_key: "" }, "Marginalia key removed."));
  document.getElementById("btn-elev-run").addEventListener("click", async () => {
    const running = elevationState.data && elevationState.data.status && elevationState.data.status.running;
    try {
      const r = await apiFetch(running ? "/api/v1/elevation/stop" : "/api/v1/elevation/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) return setElevStatus(typeof data.detail === "string" ? data.detail : "Couldn't do that.", true);
      setElevStatus(running ? "Stopping…" : "Research started.");
      if (!running && data.status && elevationState.data) handleElevationEvent("elevation_status", data.status);
    } catch (e) {
      setElevStatus("Couldn't reach PixelBro.", true);
    }
  });
  document.getElementById("btn-elev-open").addEventListener("click", () => {
    switchTab("tab-gallery");
    setGalleryKind("mindscape");
  });
  document.getElementById("elev-runs").addEventListener(
    "toggle",
    (e) => {
      const d = e.target.closest && e.target.closest("details.elev-run");
      if (!d) return;
      if (d.open) elevationState.openRuns.add(d.dataset.run);
      else elevationState.openRuns.delete(d.dataset.run);
    },
    true
  );
}

/* ==================== GALLERY: AI-GEN (PixelBro's own creations) ==================== */
const aigenState = { items: [], canDelete: false, running: false, deleteArmed: null };

async function loadAiGen() {
  try {
    const r = await apiFetch("/api/v1/ai-gen");
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const data = await r.json();
    aigenState.items = data.creations || [];
    aigenState.canDelete = !!data.can_delete;
    aigenState.running = !!data.running;
  } catch (e) {
    const grid = document.getElementById("aigen-grid");
    if (grid) grid.innerHTML = `<div class="gallery-empty">Could not load PixelBro's creations (${escapeHtml(e.message)}).</div>`;
    return;
  }
  renderAiGen();
}

function creationThumb(c) {
  // Games and songs show their poster / cover art; GIFs, artwork and pictures show themselves
  return c.kind === "game" || c.kind === "song" ? c.poster_url : c.url;
}

function creationRecipeLabel(c) {
  const lines = c.code.split("\n").length;
  if (c.kind === "song") return "Lyrics and style";
  if (c.kind === "picture") return "The prompt";
  return `How I made it (${c.kind === "game" ? "HTML + JavaScript" : "Python"}, ${lines} lines)`;
}

function renderAiGen() {
  const grid = document.getElementById("aigen-grid");
  if (!grid) return;
  const q = (document.getElementById("gallery-search")?.value || "").trim().toLowerCase();
  const items = aigenState.items.filter((c) => !q || [c.title, c.idea, c.note, c.kind_label].join(" ").toLowerCase().includes(q));
  setText(document.getElementById("aigen-status"), aigenState.running ? "PixelBro is making something right now…" : "");
  const countBadge = document.getElementById("gallery-count-badge");
  if (countBadge) countBadge.textContent = `${aigenState.items.length} CREATION${aigenState.items.length === 1 ? "" : "S"}`;
  if (!items.length) {
    grid.innerHTML = `<div class="gallery-empty">${q ? "Nothing matches that search." : "Nothing yet. PixelBro makes things in his free time, or ask him in chat: \u201cmake a mini-game about…\u201d."}</div>`;
    return;
  }
  grid.innerHTML = items.map((c) => {
    const thumb = creationThumb(c);  // GIFs animate right in the card
    const badge = c.kind === "game" ? "▶ Play" : c.kind === "song" ? "♪ Listen" : "";
    return `<button type="button" class="aigen-card" data-open-creation="${escapeHtml(c.id)}">
      <span class="aigen-thumb">${thumb ? `<img src="${escapeHtml(thumb)}" alt="" loading="lazy">` : c.kind === "song" ? `<span class="aigen-song-note">♪</span>` : ""}${badge ? `<span class="aigen-play">${badge}</span>` : ""}</span>
      <span class="aigen-meta"><span class="aigen-chip aigen-${escapeHtml(c.kind)}">${escapeHtml(c.kind_label)}</span><span>${escapeHtml(formatGalleryDate(c.created_at))}</span></span>
      <span class="aigen-title">${escapeHtml(c.title)}</span>
      <span class="aigen-note">${escapeHtml(c.note || c.idea || "")}</span>
    </button>`;
  }).join("");
}

async function openCreation(id) {
  const body = openViewerShell();
  if (!body) return;
  fileViewerId = null;
  mindscapeState.viewerId = null;
  aigenState.deleteArmed = null;
  let c;
  try {
    const r = await apiFetch(`/api/v1/ai-gen/${encodeURIComponent(id)}`);
    if (!r.ok) throw new Error(r.status === 404 ? "This creation was deleted." : `HTTP ${r.status}`);
    c = (await r.json()).creation;
  } catch (e) {
    document.getElementById("file-viewer-title").textContent = "Can't open this";
    body.innerHTML = `<div class="file-viewer-desc bad">${escapeHtml(e.message)}</div>`;
    return;
  }
  document.getElementById("file-viewer-title").textContent = c.title;
  const who = c.trigger === "request" && c.requested_by ? `made for ${c.requested_by}` : c.trigger === "free time" ? "made in his free time" : "made on request";
  document.getElementById("file-viewer-meta").textContent = [c.kind_label, who, formatGalleryDate(c.created_at), c.mood ? `mood: ${c.mood}` : ""].filter(Boolean).join(" · ");
  const media = c.kind === "game"
    // Sandboxed: no same-origin, so the game can't reach PixelBro (it's also served with a sandboxing CSP)
    ? `<div class="aigen-game"><iframe src="${escapeHtml(c.url)}" sandbox="allow-scripts allow-pointer-lock" referrerpolicy="no-referrer" title="${escapeHtml(c.title)}" allow="fullscreen"></iframe></div>
       <div class="aigen-hint">Click the game first, then use the keyboard, or tap and drag on a phone.</div>`
    : c.kind === "song"
    ? `${c.poster_url ? `<img class="file-viewer-img aigen-img aigen-cover" src="${escapeHtml(c.poster_url)}" alt="Cover art for ${escapeHtml(c.title)}">` : ""}
       <div class="aigen-audio">${mpCardButtons(c.url, c.title, c.poster_url)}</div>`
    : `<img class="file-viewer-img aigen-img" src="${escapeHtml(c.url)}" alt="${escapeHtml(c.title)}">`;
  body.innerHTML = `${media}
    <div class="aigen-note-box"><span class="aigen-note-by">PixelBro</span>${escapeHtml(c.note || "")}</div>
    ${c.idea ? `<div class="file-viewer-desc"><strong>The idea:</strong> ${escapeHtml(c.idea)}</div>` : ""}
    ${c.code ? `<details class="aigen-code"><summary>${creationRecipeLabel(c)}</summary><pre class="file-viewer-code">${escapeHtml(c.code)}</pre></details>` : ""}`;
  const foot = document.getElementById("file-viewer-foot");
  foot.innerHTML = `
    ${aigenState.canDelete ? `<button type="button" class="btn-outline btn-danger" data-delete-creation="${escapeHtml(c.id)}">Delete</button>` : ""}
    <span class="file-viewer-spacer"></span>
    <a class="btn-outline" href="${escapeHtml(c.url)}" target="_blank" rel="noopener noreferrer">${c.kind === "game" ? "Open full screen" : "Open"}</a>`;
}

function initAiGen() {
  const stream = document.getElementById("chat-stream") || document.body;
  stream.addEventListener("click", (e) => {
    const card = e.target.closest(".aigen-msg-card[data-open-creation]");
    if (card) openCreation(card.dataset.openCreation);
  });
  const grid = document.getElementById("aigen-grid");
  if (grid) grid.addEventListener("click", (e) => {
    const card = e.target.closest("[data-open-creation]");
    if (card) openCreation(card.dataset.openCreation);
  });
  document.addEventListener("click", async (e) => {
    const del = e.target.closest("[data-delete-creation]");
    if (!del) return;
    const id = del.dataset.deleteCreation;
    if (aigenState.deleteArmed !== id) {
      aigenState.deleteArmed = id;
      del.textContent = "Tap again to delete";
      return;
    }
    const r = await apiFetch(`/api/v1/ai-gen/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (r.ok) {
      closeFileViewer();
      loadAiGen();
    }
  });
}

async function loadMindscape() {
  const list = document.getElementById("ms-list");
  if (!canAdminNow()) {
    if (list) list.innerHTML = `<div class="gallery-empty">Only the Host and admins can open the Mindscape.</div>`;
    return;
  }
  try {
    const wantSources = mindscapeState.view === "sources";
    const [a, b] = await Promise.all([apiFetch("/api/v1/mindscape"), wantSources ? apiFetch("/api/v1/mindscape/sources") : Promise.resolve(null)]);
    if (!a.ok) throw new Error(`HTTP ${a.status}`);
    const data = await a.json();
    mindscapeState.entries = data.entries || [];
    mindscapeState.stats = data.stats || null;
    if (b && b.ok) mindscapeState.sources = (await b.json()).sources || [];
  } catch (e) {
    if (list) list.innerHTML = `<div class="gallery-empty">Could not load the Mindscape (${escapeHtml(e.message)}).</div>`;
    return;
  }
  renderMindscape();
}

function msCardHtml(e) {
  const sites = [...new Set((e.sources || []).map((s) => s.domain).filter(Boolean))].slice(0, 3).join(", ");
  const meta = [formatGalleryDate(e.created_at), `${e.source_count} source${e.source_count === 1 ? "" : "s"}`, sites].filter(Boolean).join(" · ");
  return `
    <button type="button" class="ms-card" data-open-note="${escapeHtml(e.entry_id)}">
      <span class="ms-card-top">
        <span class="ms-chip${e.mode === "discovery" ? " is-discovery" : ""}">${e.mode === "discovery" ? "Discovery" : "Your topic"}</span>
        <span class="ms-card-topic">${escapeHtml(e.topic)}</span>
      </span>
      <span class="ms-card-title">${escapeHtml(e.title)}</span>
      <span class="ms-card-excerpt">${escapeHtml(e.excerpt || "")}</span>
      <span class="ms-card-meta">${escapeHtml(meta)}</span>
    </button>`;
}

function msSourceHtml(s) {
  const [label, cls] = MS_SOURCE_STATUS[s.status] || [s.status, "state-info"];
  const href = /^https?:\/\//i.test(s.url || "") ? s.url : "";
  const name = escapeHtml(s.title || s.url);
  return `
    <div class="ms-source">
      <span class="state-chip ${cls}">${escapeHtml(label)}</span>
      <span class="ms-source-main">
        ${href ? `<a href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer nofollow">${name}</a>` : `<span>${name}</span>`}
        <span class="ms-source-meta">${escapeHtml([s.domain, formatGalleryDate(s.fetched_at), s.detail].filter(Boolean).join(" · "))}</span>
      </span>
    </div>`;
}

// Sources grouped by the note they went into (one group per study session): the pages it read, then the ones
// it skipped and why.
function msSourceGroupsHtml(rows) {
  const groups = new Map();
  rows.forEach((s) => {
    const key = s.run_id || s.entry_id || "other";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(s);
  });
  return [...groups.values()]
    .map((items) => {
      const first = items[0];
      const noteId = items.find((s) => s.entry_id)?.entry_id || first.run_entry_id || "";
      const noteTitle = items.find((s) => s.note_title)?.note_title || "";
      const read = items.filter((s) => s.status === "read");
      const skipped = items.filter((s) => s.status !== "read");
      const when = formatGalleryDate(first.run_started || first.fetched_at);
      const head = noteId && noteTitle
        ? `<button type="button" class="ms-group-title" data-open-note="${escapeHtml(noteId)}">${escapeHtml(noteTitle)}</button>`
        : `<span class="ms-group-title is-plain">${escapeHtml(first.run_topic ? `${first.run_topic}: nothing learned` : "Pages without a note")}</span>`;
      const meta = [first.run_topic && noteTitle ? first.run_topic : "", when, `${read.length} read`, skipped.length ? `${skipped.length} skipped` : ""].filter(Boolean).join(" · ");
      return `
        <section class="ms-group">
          <div class="ms-group-head">${head}<span class="ms-group-meta">${escapeHtml(meta)}</span></div>
          ${read.length ? `<div class="ms-group-rows">${read.map(msSourceHtml).join("")}</div>` : ""}
          ${skipped.length ? `<details class="ms-group-skipped"><summary>Skipped pages (${skipped.length})</summary><div class="ms-group-rows">${skipped.map(msSourceHtml).join("")}</div></details>` : ""}
        </section>`;
    })
    .join("");
}

function renderMindscape() {
  const list = document.getElementById("ms-list");
  if (!list || musicState.kind !== "mindscape") return;
  const st = mindscapeState.stats || { notes: 0, sources_read: 0, sources_skipped: 0, sites: 0 };
  const statsEl = document.getElementById("ms-stats");
  if (statsEl) {
    statsEl.innerHTML = `
      <div><span>Notes</span><strong>${Number(st.notes) || 0}</strong></div>
      <div><span>Pages read</span><strong class="accent-ok">${Number(st.sources_read) || 0}</strong></div>
      <div><span>Skipped</span><strong>${Number(st.sources_skipped) || 0}</strong></div>
      <div><span>Sites</span><strong>${Number(st.sites) || 0}</strong></div>`;
  }
  const badge = document.getElementById("gallery-count-badge");
  if (badge) badge.textContent = `${st.notes || 0} NOTE${st.notes === 1 ? "" : "S"}`;
  document.querySelectorAll("[data-ms-view]").forEach((b) => b.classList.toggle("is-selected", b.dataset.msView === mindscapeState.view));
  const q = (galleryState.query || "").toLowerCase();
  if (mindscapeState.view === "sources") {
    const rows = mindscapeState.sources.filter((s) => !q || [s.title, s.domain, s.detail, s.url].join(" ").toLowerCase().includes(q));
    list.className = "ms-list ms-sources-list";
    list.innerHTML = rows.length
      ? msSourceGroupsHtml(rows)
      : `<div class="gallery-empty">${mindscapeState.sources.length ? `No sources match \u201c${escapeHtml(galleryState.query)}\u201d.` : "PixelBro hasn't visited any pages yet."}</div>`;
    return;
  }
  const rows = mindscapeState.entries.filter((e) => !q || [e.title, e.topic, e.question, e.excerpt].join(" ").toLowerCase().includes(q));
  list.className = "ms-list";
  if (!mindscapeState.entries.length) {
    list.innerHTML = `<div class="gallery-empty">Nothing learned yet. PixelBro studies twice a day once the Elevation Protocol is on, or press Research now in Settings › Elevation Protocol.</div>`;
    return;
  }
  list.innerHTML = rows.length ? rows.map(msCardHtml).join("") : `<div class="gallery-empty">No notes match “${escapeHtml(galleryState.query)}”.</div>`;
}

function linkCitations(html, sources) {
  const byN = {};
  (sources || []).forEach((s) => { byN[s.n] = s; });
  return html.replace(/\[(\d{1,2})\]/g, (m, n) => {
    const s = byN[Number(n)];
    if (!s || !/^https?:\/\//i.test(s.url || "")) return m;
    return `<a class="ms-cite" href="${escapeHtml(s.url)}" target="_blank" rel="noopener noreferrer nofollow" title="${escapeHtml(s.domain || "")}">${n}</a>`;
  });
}

async function openMindscapeNote(entryId) {
  const body = openViewerShell();
  if (!body) return;
  fileViewerId = null;
  mindscapeState.viewerId = entryId;
  mindscapeState.forgetArmed = null;
  let e;
  try {
    const r = await apiFetch(`/api/v1/mindscape/${encodeURIComponent(entryId)}`);
    if (!r.ok) throw new Error(r.status === 404 ? "This note was forgotten." : r.status === 403 ? "Only the Host and admins can open the Mindscape." : `HTTP ${r.status}`);
    e = (await r.json()).entry;
  } catch (err) {
    document.getElementById("file-viewer-title").textContent = "Can't open this note";
    body.innerHTML = `<div class="gallery-empty">${escapeHtml(err.message)}</div>`;
    return;
  }
  if (mindscapeState.viewerId !== entryId) return;
  document.getElementById("file-viewer-title").textContent = e.title;
  document.getElementById("file-viewer-meta").textContent = [
    e.mode === "discovery" ? "Discovered by PixelBro" : "Your topic",
    e.topic,
    formatGalleryDate(e.created_at),
  ].filter(Boolean).join(" · ");
  const notesByTitle = {};
  (e.source_notes || []).forEach((s) => { notesByTitle[s.title] = s.notes; });
  const sources = (e.sources || [])
    .map((s) => {
      const href = /^https?:\/\//i.test(s.url || "") ? s.url : "";
      const notes = notesByTitle[s.title];
      return `
        <li>
          <div class="ms-src-head">
            ${href ? `<a href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer nofollow">${escapeHtml(s.title || s.url)}</a>` : escapeHtml(s.title || "")}
            <span class="ms-src-domain">${escapeHtml(s.domain || "")}</span>
          </div>
          ${notes ? `<details class="ms-src-notes"><summary>Notes PixelBro took</summary><div class="msg-body">${formatMarkdownLite(notes)}</div></details>` : ""}
        </li>`;
    })
    .join("");
  body.innerHTML = `
    ${e.question ? `<div class="ms-note-question"><span>The question</span>${escapeHtml(e.question)}</div>` : ""}
    <div class="file-viewer-doc msg-body ms-note-summary">${linkCitations(formatMarkdownLite(e.summary || ""), e.sources)}</div>
    ${(e.key_facts || []).length ? `<h4 class="ms-note-h">Key facts</h4><ul class="ms-facts">${e.key_facts.map((f) => `<li>${linkCitations(escapeHtml(f), e.sources)}</li>`).join("")}</ul>` : ""}
    ${sources ? `<h4 class="ms-note-h">Sources</h4><ol class="ms-src-list">${sources}</ol>` : ""}
    ${(e.next_questions || []).length ? `<h4 class="ms-note-h">What it wants to look into next</h4><ul class="ms-next">${e.next_questions.map((q) => `<li>${escapeHtml(q)}</li>`).join("")}</ul>` : ""}`;
  renderMindscapeFoot(e);
}

function renderMindscapeFoot(e) {
  const foot = document.getElementById("file-viewer-foot");
  if (!foot) return;
  const armed = mindscapeState.forgetArmed === e.entry_id;
  foot.innerHTML = `
    <button type="button" class="btn-outline btn-danger" data-forget-note="${escapeHtml(e.entry_id)}">${armed ? "Tap again to forget" : "Forget this note"}</button>
    <span class="file-viewer-spacer"></span>
    <button type="button" class="btn-crimson" data-ask-note="${escapeHtml(e.entry_id)}">Ask PixelBro about it</button>`;
  foot.dataset.note = JSON.stringify({ entry_id: e.entry_id, title: e.title });
}

function initMindscape() {
  document.querySelectorAll("[data-ms-view]").forEach((b) =>
    b.addEventListener("click", () => {
      mindscapeState.view = b.dataset.msView;
      renderMindscape();
      loadMindscape();
    })
  );
  document.addEventListener("click", async (ev) => {
    const open = ev.target.closest("[data-open-note]");
    if (open) {
      ev.preventDefault();
      openMindscapeNote(open.dataset.openNote);
      return;
    }
    const foot = document.getElementById("file-viewer-foot");
    const ask = ev.target.closest("[data-ask-note]");
    if (ask && foot) {
      const n = JSON.parse(foot.dataset.note || "{}");
      closeFileViewer();
      switchTab("tab-command");
      const input = document.getElementById("prompt-input");
      if (input) {
        input.value = `What did you learn about ${n.title || "that"}?`;
        input.focus();
      }
      return;
    }
    const forget = ev.target.closest("[data-forget-note]");
    if (forget && foot) {
      const id = forget.dataset.forgetNote;
      const n = JSON.parse(foot.dataset.note || "{}");
      if (mindscapeState.forgetArmed !== id) {
        mindscapeState.forgetArmed = id;
        renderMindscapeFoot(n);
        setTimeout(() => {
          if (mindscapeState.forgetArmed === id) {
            mindscapeState.forgetArmed = null;
            if (mindscapeState.viewerId === id) renderMindscapeFoot(n);
          }
        }, 4000);
        return;
      }
      mindscapeState.forgetArmed = null;
      const r = await apiFetch(`/api/v1/mindscape/${encodeURIComponent(id)}`, { method: "DELETE" });
      if (r.ok || r.status === 404) {
        closeFileViewer();
        mindscapeState.entries = mindscapeState.entries.filter((x) => x.entry_id !== id);
        renderMindscape();
        loadMindscape();
      }
    }
  });
}

/* ==================== Home Screen app: keep games and downloads inside PixelBro ==================== */
// An iOS Home Screen app has no browser chrome: following a download link, or a link that opens a "new tab",
// replaces PixelBro with the file and leaves no way back. So games always open in an in-app full-screen player,
// and in the Home Screen app downloads open a save sheet that hands the file to the iOS share sheet
// (Save Image, Save Video, Save to Files...).
const isHomeScreenApp =
  navigator.standalone === true || Boolean(window.matchMedia && window.matchMedia("(display-mode: standalone)").matches);
const MEDIA_PATH = /\.(png|jpe?g|gif|webp|mp4|mov|m4v|webm|mp3|m4a|wav|flac|ogg|aac|pdf|txt|md|csv|json|jsonl|zip)$/i;
const MIME_EXT = { "image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp", "video/mp4": "mp4",
  "video/quicktime": "mov", "audio/mpeg": "mp3", "audio/wav": "wav", "audio/x-wav": "wav", "audio/flac": "flac",
  "audio/mp4": "m4a", "application/pdf": "pdf", "text/plain": "txt" };

let inappOverlay = null;
let inappAbort = null;

function closeInappOverlay() {
  if (inappAbort) { inappAbort.abort(); inappAbort = null; }
  if (!inappOverlay) return;
  inappOverlay.querySelectorAll("video, audio").forEach((m) => { try { m.pause(); } catch (_) {} });
  inappOverlay.remove();
  inappOverlay = null;
  document.documentElement.classList.remove("inapp-open");
}

function openInappOverlay(title, kind) {
  closeInappOverlay();
  const o = document.createElement("div");
  o.className = `inapp-overlay inapp-${kind}`;
  o.setAttribute("role", "dialog");
  o.setAttribute("aria-modal", "true");
  o.innerHTML = `
    <div class="inapp-bar">
      <button type="button" class="inapp-close" aria-label="Back to PixelBro">‹ Back</button>
      <span class="inapp-title"></span>
      <span class="inapp-bar-spacer"></span>
    </div>
    <div class="inapp-body"></div>`;
  o.querySelector(".inapp-title").textContent = title || "";
  o.querySelector(".inapp-close").addEventListener("click", closeInappOverlay);
  document.body.appendChild(o);
  document.documentElement.classList.add("inapp-open");
  inappOverlay = o;
  return o.querySelector(".inapp-body");
}

function openGamePlayer(url, title) {
  const body = openInappOverlay(title || "Mini-game", "game");
  // Same sandbox as the Gallery viewer: no same-origin, so the game can't reach PixelBro.
  body.innerHTML = `<iframe src="${escapeHtml(url)}" sandbox="allow-scripts allow-pointer-lock" referrerpolicy="no-referrer" allow="fullscreen" title="${escapeHtml(title || "Mini-game")}"></iframe>`;
  const frame = body.querySelector("iframe");
  frame.addEventListener("load", () => { try { frame.focus(); } catch (_) {} });
}

function saveFileName(url, hint, mime) {
  let name = (hint || "").trim();
  if (!name) {
    try { name = decodeURIComponent(new URL(url, location.href).pathname.split("/").pop() || ""); } catch (_) { name = ""; }
  }
  name = name.replace(/[\\/:*?"<>|]+/g, "").trim() || "pixelbro";
  if (!/\.[A-Za-z0-9]{2,5}$/.test(name)) name += `.${MIME_EXT[(mime || "").split(";")[0]] || "bin"}`;
  return name;
}

async function openSaveSheet(url, hint) {
  const body = openInappOverlay("Save", "save");
  const kindOf = (mime) => (mime.startsWith("image/") ? "image" : mime.startsWith("video/") ? "video" : mime.startsWith("audio/") ? "audio" : "file");
  body.innerHTML = `<div class="inapp-preview"></div><div class="inapp-status">Getting the file ready…</div><div class="inapp-actions"></div>`;
  const status = body.querySelector(".inapp-status");
  const preview = body.querySelector(".inapp-preview");
  const actions = body.querySelector(".inapp-actions");
  const ctrl = new AbortController();
  inappAbort = ctrl;
  let blob;
  try {
    const res = await apiFetch(url, { signal: ctrl.signal });
    if (!res.ok) throw new Error(res.status === 404 ? "This file no longer exists." : `The server said ${res.status}.`);
    const total = Number(res.headers.get("Content-Length")) || 0;
    const type = (res.headers.get("Content-Type") || "application/octet-stream").split(";")[0];
    if (res.body && res.body.getReader && total > 2 * 1024 * 1024) {
      const reader = res.body.getReader();
      const chunks = [];
      let got = 0;
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        chunks.push(value);
        got += value.length;
        status.textContent = `Getting the file ready… ${Math.round((got / total) * 100)}%`;
      }
      blob = new Blob(chunks, { type });
    } else {
      blob = new Blob([await res.blob()], { type });
    }
  } catch (e) {
    if (ctrl.signal.aborted) return;
    status.textContent = `Couldn't get the file. ${e.message || ""}`;
    status.classList.add("bad");
    return;
  } finally {
    if (inappAbort === ctrl) inappAbort = null;
  }
  if (!inappOverlay || !inappOverlay.contains(body)) return; // closed while loading
  const name = saveFileName(url, hint, blob.type);
  inappOverlay.querySelector(".inapp-title").textContent = name;
  const objUrl = URL.createObjectURL(blob);
  const kind = kindOf(blob.type);
  preview.innerHTML =
    kind === "image" ? `<img src="${objUrl}" alt="">`
    : kind === "video" ? `<video src="${objUrl}" controls playsinline></video>`
    : kind === "audio" ? `<audio src="${objUrl}" controls></audio>`
    : `<div class="inapp-file-icon">📄</div>`;
  const observer = new MutationObserver(() => {
    if (!document.body.contains(body)) { URL.revokeObjectURL(objUrl); observer.disconnect(); }
  });
  observer.observe(document.body, { childList: true });

  const file = new File([blob], name, { type: blob.type });
  const sizeMb = blob.size / 1024 / 1024;
  const sizeText = sizeMb >= 1 ? `${sizeMb.toFixed(1)} MB` : `${Math.max(1, Math.round(blob.size / 1024))} KB`;
  const canShare = Boolean(navigator.canShare && navigator.share && navigator.canShare({ files: [file] }));
  if (canShare) {
    status.textContent = `${name} · ${sizeText}`;
    const saveLabel = kind === "image" ? "Save to Photos or Files" : kind === "video" ? "Save video or share" : "Save to Files or share";
    actions.innerHTML = `<button type="button" class="btn-crimson inapp-save">${saveLabel}</button>`;
    actions.querySelector(".inapp-save").addEventListener("click", async () => {
      try {
        await navigator.share({ files: [file], title: name });
        status.textContent = "Done. Tap Back to return to PixelBro.";
      } catch (e) {
        if (e && e.name === "AbortError") return; // the share sheet was dismissed
        status.textContent = `Couldn't open the share sheet: ${e.message || e}`;
      }
    });
  } else {
    status.textContent =
      kind === "image" ? "Press and hold the picture, then choose Save to Photos."
      : `${name} · ${sizeText}. This device can't save it from the app: open PixelBro in Safari to download it.`;
  }
}

document.addEventListener(
  "click",
  (e) => {
    if (e.defaultPrevented || e.button > 0 || e.metaKey || e.ctrlKey || e.shiftKey) return;
    const a = e.target.closest && e.target.closest("a[href]");
    if (!a) return;
    let url;
    try { url = new URL(a.href, location.href); } catch (_) { return; }
    if (url.origin !== location.origin) return; // other sites open in a Safari sheet that has its own Done button
    if (/^\/static\/generated_ai\/[^/]+\.html$/.test(url.pathname)) {
      e.preventDefault();
      const viewerTitle = document.getElementById("file-viewer-title");
      openGamePlayer(url.href, a.dataset.title || (viewerTitle && viewerTitle.textContent) || "Mini-game");
      return;
    }
    if (!isHomeScreenApp) return;
    if (a.hasAttribute("download") || (a.target === "_blank" && MEDIA_PATH.test(url.pathname))) {
      e.preventDefault();
      openSaveSheet(url.href, a.getAttribute("download") || "");
    }
  },
  true
);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && inappOverlay && !inappOverlay.classList.contains("inapp-game")) closeInappOverlay();
});


/* ==================== Delegated actions (no inline event handlers) ==================== */
// The page's security policy runs only scripts it knows (no inline onclick=...), so buttons rendered from templates
// name their action in data-call / data-change-call instead. Only the functions listed here can be called.
const DATA_CALLS = new Set([
  "revokeRemoteDeviceById", "switchActiveChat", "analyzeProfileHistory", "togglePublicPreview", "openProfileEditor",
  "deleteUserProfileById", "deleteTaskItem", "deleteMemoryItem", "regenerateImageFromCard",
]);
const DATA_CALLS_WITH_ELEMENT = new Set(["regenerateImageFromCard"]); // these take the button itself
const DATA_CHANGE_CALLS = new Set([
  "toggleRemoteDeviceShowCode", "toggleRemoteDeviceAdmin", "toggleRemoteDeviceOp", "toggleTaskItem", "signInRemoteDevice",
]);
const DATA_CALLS_NUMERIC = new Set(["deleteTaskItem", "deleteMemoryItem", "toggleTaskItem"]); // ids that are numbers
function dataCallArg(el) {
  const raw = el.dataset.arg || "";
  return DATA_CALLS_NUMERIC.has(el.dataset.call || el.dataset.changeCall) ? Number(raw) : raw;
}
document.addEventListener("click", (e) => {
  const el = e.target.closest && e.target.closest("[data-call]");
  if (!el || !DATA_CALLS.has(el.dataset.call) || typeof window[el.dataset.call] !== "function") return;
  if (DATA_CALLS_WITH_ELEMENT.has(el.dataset.call)) window[el.dataset.call](el);
  else window[el.dataset.call](dataCallArg(el), el);
});
document.addEventListener("change", (e) => {
  const el = e.target;
  if (!el || !el.dataset || !DATA_CHANGE_CALLS.has(el.dataset.changeCall) || typeof window[el.dataset.changeCall] !== "function") return;
  window[el.dataset.changeCall](dataCallArg(el), el.checked, el);
});
document.addEventListener("error", (e) => {
  const el = e.target;
  if (el && el.tagName === "IMG" && el.hasAttribute("data-remove-on-error")) el.remove();
}, true);

// ==================== HOST > ADVANCED > DATABASE ROWS ====================
// Every device and person row in the database (Host Mac only), with outright deletion. Loaded when the panel opens.
const rawDb = { kind: "devices", data: null, selected: new Set() };
const RAWDB_TIME_COLS = new Set(["first_paired_at", "last_seen_at", "token_rotated_at", "key_bound_at", "created_at", "updated_at"]);
const RAWDB_LONG_COLS = new Set(["user_agent", "humor_and_tone", "response_directive", "bio_summary", "learned_traits", "public_summary", "style_requests"]);

function rawDbKey(row) { return rawDb.kind === "devices" ? row.device_id : row.profile_id; }

function rawDbCell(col, v) {
  if (v === null || v === undefined || v === "") return "";
  if (RAWDB_TIME_COLS.has(col) && Number(v) > 0) return new Date(Number(v) * 1000).toLocaleString();
  return String(v);
}

async function loadRawDb() {
  const status = document.getElementById("rawdb-status");
  if (!sessionCtx.is_physical_host || !status) return;
  status.textContent = "Loading…";
  try {
    const r = await apiFetch(`/api/v1/admin/db/${rawDb.kind}`);
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
    rawDb.data = await r.json();
  } catch (e) {
    rawDb.data = null;
    status.textContent = `Couldn't load the rows (${e.message}).`;
    renderRawDb();
    return;
  }
  const live = new Set(rawDb.data.rows.map(rawDbKey));
  rawDb.selected.forEach((k) => { if (!live.has(k)) rawDb.selected.delete(k); });
  renderRawDb();
}

function renderRawDb() {
  const table = document.getElementById("rawdb-table");
  const status = document.getElementById("rawdb-status");
  const delBtn = document.getElementById("rawdb-delete");
  const revokedWrap = document.querySelector(".rawdb-revoked-wrap");
  if (!table) return;
  if (revokedWrap) revokedWrap.style.display = rawDb.kind === "devices" ? "" : "none";
  const d = rawDb.data;
  if (!d) { table.innerHTML = ""; if (delBtn) delBtn.disabled = true; return; }
  const q = (document.getElementById("rawdb-filter")?.value || "").trim().toLowerCase();
  const revokedOnly = rawDb.kind === "devices" && document.getElementById("rawdb-revoked-only")?.checked;
  const protectedIds = new Set(d.protected || []);
  const rows = d.rows.filter((r) => (!revokedOnly || Number(r.revoked) === 1)
    && (!q || d.columns.some((c) => String(r[c] ?? "").toLowerCase().includes(q))));
  const selectable = rows.filter((r) => !protectedIds.has(rawDbKey(r)));
  const allOn = selectable.length > 0 && selectable.every((r) => rawDb.selected.has(rawDbKey(r)));
  table.innerHTML = `
    <thead><tr>
      <th><input type="checkbox" id="rawdb-all" ${allOn ? "checked" : ""} ${selectable.length ? "" : "disabled"} aria-label="Select every shown row"></th>
      ${d.columns.map((c) => `<th>${escapeHtml(c)}</th>`).join("")}
    </tr></thead>
    <tbody>${rows.map((r) => {
      const key = rawDbKey(r);
      const locked = protectedIds.has(key);
      const sel = rawDb.selected.has(key);
      return `<tr class="${Number(r.revoked) === 1 ? "rawdb-revoked" : ""} ${sel ? "rawdb-selected" : ""}">
        <td>${locked ? `<span class="rawdb-lock" title="Built-in: can't be deleted">🔒</span>`
          : `<input type="checkbox" data-rawdb-key="${escapeHtml(key)}" ${sel ? "checked" : ""} aria-label="Select ${escapeHtml(key)}">`}</td>
        ${d.columns.map((c) => RAWDB_LONG_COLS.has(c)
          ? `<td class="rawdb-long"><div class="rawdb-clip">${escapeHtml(rawDbCell(c, r[c]))}</div></td>`
          : `<td>${escapeHtml(rawDbCell(c, r[c]))}</td>`).join("")}
      </tr>`;
    }).join("")}</tbody>`;
  if (status) {
    status.textContent = `${d.table}: ${d.rows.length} row${d.rows.length === 1 ? "" : "s"}`
      + (rows.length !== d.rows.length ? `, ${rows.length} shown` : "")
      + (rawDb.selected.size ? ` · ${rawDb.selected.size} selected` : "");
  }
  if (delBtn) {
    delBtn.disabled = rawDb.selected.size === 0;
    delBtn.textContent = rawDb.selected.size ? `Delete ${rawDb.selected.size} selected` : "Delete selected";
  }
  table.querySelector("#rawdb-all")?.addEventListener("change", (e) => {
    selectable.forEach((r) => (e.target.checked ? rawDb.selected.add(rawDbKey(r)) : rawDb.selected.delete(rawDbKey(r))));
    renderRawDb();
  });
  table.querySelectorAll("input[data-rawdb-key]").forEach((cb) => cb.addEventListener("change", () => {
    cb.checked ? rawDb.selected.add(cb.dataset.rawdbKey) : rawDb.selected.delete(cb.dataset.rawdbKey);
    renderRawDb();
  }));
}

async function deleteRawDbSelected() {
  const ids = [...rawDb.selected];
  if (!ids.length || !rawDb.data) return;
  const byKey = new Map(rawDb.data.rows.map((r) => [rawDbKey(r), r]));
  const names = ids.slice(0, 12).map((k) => {
    const r = byKey.get(k) || {};
    return `• ${r.device_name || r.display_name || k} (${k})`;
  }).join("\n") + (ids.length > 12 ? `\n…and ${ids.length - 12} more` : "");
  const what = rawDb.kind === "devices" ? (ids.length === 1 ? "device" : "devices") : (ids.length === 1 ? "person" : "people");
  const extra = rawDb.kind === "devices"
    ? "They're signed out at once and would have to pair again."
    : "Their dossier is deleted; devices signed in as them move to Guest. Their chats stay.";
  if (!confirm(`Permanently delete ${ids.length} ${what} from the database?\n\n${names}\n\n${extra}\n\nThis can't be undone.`)) return;
  const status = document.getElementById("rawdb-status");
  try {
    const r = await apiFetch("/api/v1/admin/db/delete", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ kind: rawDb.kind, ids }),
    });
    const out = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(out.detail || `HTTP ${r.status}`);
    rawDb.selected.clear();
    await loadRawDb();
    if (status) status.textContent = `Deleted ${out.deleted.length} row${out.deleted.length === 1 ? "" : "s"}`
      + (out.skipped.length ? `; ${out.skipped.length} couldn't be deleted (already gone or built-in)` : "") + ". " + status.textContent;
    if (rawDb.kind === "profiles") loadUserProfiles();
  } catch (e) {
    if (status) status.textContent = `Couldn't delete (${e.message}).`;
  }
}

(function initRawDbPanel() {
  const panel = document.getElementById("rawdb-panel");
  if (!panel) return;
  panel.addEventListener("toggle", () => { if (panel.open) loadRawDb(); });
  panel.querySelectorAll(".rawdb-tab").forEach((b) => b.addEventListener("click", () => {
    if (rawDb.kind === b.dataset.rawdb) return;
    rawDb.kind = b.dataset.rawdb;
    rawDb.selected.clear();
    rawDb.data = null;
    panel.querySelectorAll(".rawdb-tab").forEach((x) => x.classList.toggle("active", x === b));
    renderRawDb();
    loadRawDb();
  }));
  document.getElementById("rawdb-filter")?.addEventListener("input", renderRawDb);
  document.getElementById("rawdb-revoked-only")?.addEventListener("change", renderRawDb);
  document.getElementById("rawdb-refresh")?.addEventListener("click", loadRawDb);
  document.getElementById("rawdb-delete")?.addEventListener("click", deleteRawDbSelected);
})();

/* ==================== MUSIC PLAYER (2026-12-03) ====================
 * The desktop page's copy of the phone app's player (ios_app/web/js/music.js): every song PixelBro made that this
 * person may hear - the songs asked for in chats (GET /api/v1/music) and the ones he made in his free time (AI-Gen) -
 * in one library, played by ONE audio element outside the pages, so music keeps going while you move around. The Music
 * page (sidebar and phone tab bar), a floating mini player, queue (Up Next, play next), shuffle, repeat all / one, the
 * keyboard's and the system's media keys (Media Session), and every song card in chats, the Gallery and AI-Gen plays
 * through it, so only one song plays at a time. */
const MP = { el: null, lib: [], libAt: 0, loading: false, queue: [], order: [], pos: -1, playing: false, buffering: false,
  error: "", shuffle: false, repeat: "off", drag: null, q: "" };
const MP_IC = {
  play: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M7 4.5v15a1 1 0 0 0 1.5.86l12.5-7.5a1 1 0 0 0 0-1.72L8.5 3.64A1 1 0 0 0 7 4.5z"/></svg>',
  pause: '<svg viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="4" width="4.2" height="16" rx="1.2"/><rect x="13.8" y="4" width="4.2" height="16" rx="1.2"/></svg>',
  prev: '<svg viewBox="0 0 24 24" fill="currentColor"><rect x="4" y="5" width="2.6" height="14" rx="1"/><path d="M20 5.7v12.6a1 1 0 0 1-1.53.85L8.6 12.85a1 1 0 0 1 0-1.7l9.87-6.3A1 1 0 0 1 20 5.7z"/></svg>',
  next: '<svg viewBox="0 0 24 24" fill="currentColor"><rect x="17.4" y="5" width="2.6" height="14" rx="1"/><path d="M4 5.7v12.6a1 1 0 0 0 1.53.85l9.87-6.3a1 1 0 0 0 0-1.7L5.53 4.85A1 1 0 0 0 4 5.7z"/></svg>',
  shuffle: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 3 21 3 21 8"/><line x1="4" y1="20" x2="21" y2="3"/><polyline points="21 16 21 21 16 21"/><line x1="15" y1="15" x2="21" y2="21"/><line x1="4" y1="4" x2="9" y2="9"/></svg>',
  repeat: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="17 1 21 5 17 9"/><path d="M3 11V9a4 4 0 0 1 4-4h14"/><polyline points="7 23 3 19 7 15"/><path d="M21 13v2a4 4 0 0 1-4 4H3"/></svg>',
  note: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>',
  queue: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="4" y1="6" x2="15" y2="6"/><line x1="4" y1="12" x2="15" y2="12"/><line x1="4" y1="18" x2="11" y2="18"/><path d="M17 15v6l4-3z" fill="currentColor"/></svg>',
  close: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><line x1="6" y1="6" x2="18" y2="18"/><line x1="18" y1="6" x2="6" y2="18"/></svg>',
};
const mpCurrent = () => (MP.pos >= 0 && MP.pos < MP.order.length ? MP.queue[MP.order[MP.pos]] || null : null);
const mpUpNext = () => MP.order.slice(MP.pos + 1).map((i) => MP.queue[i]).filter(Boolean);
const mpFmt = (s) => { s = Math.max(0, Math.floor(Number(s) || 0)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
const mpDur = () => (MP.el && isFinite(MP.el.duration) && MP.el.duration > 0 ? MP.el.duration : mpCurrent()?.dur || 0);
const mpNow = () => (MP.drag != null ? MP.drag * mpDur() : MP.el ? MP.el.currentTime || 0 : 0);
const mpPct = () => { const d = mpDur(); return d ? `${Math.min(100, (mpNow() / d) * 100).toFixed(2)}%` : "0%"; };
function mpHue(t) { let x = 7; for (const ch of t || "") x = (x * 31 + ch.charCodeAt(0)) >>> 0; return x % 360; }
function mpArt(s, cls = "") {
  return `<span class="mp-art ${cls}" style="--h:${mpHue(s?.title)}">${MP_IC.note}${s?.poster ? `<img src="${escapeHtml(s.poster)}" alt="" loading="lazy">` : ""}</span>`;
}

/** Play / Play next buttons for a song card (chats, Gallery, AI-Gen); they show "Pause" while that song plays. */
function mpCardButtons(url, title, poster) {
  if (!url) return "";
  const a = `data-mp-url="${escapeHtml(url)}" data-mp-title="${escapeHtml(title || "Song")}"${poster ? ` data-mp-poster="${escapeHtml(poster)}"` : ""}`;
  const on = mpCurrent()?.url === url && MP.playing;
  return `<div class="mp-card-row">
      <button type="button" class="mp-card-play${on ? " on" : ""}" ${a} data-mp-act="toggle"><span class="mp-ic">${on ? MP_IC.pause : MP_IC.play}</span><span class="mp-lbl">${on ? "Pause" : "Play"}</span></button>
      <button type="button" class="mp-card-next" ${a} data-mp-act="next" title="Play this after the current song">${MP_IC.queue}<span>Play next</span></button>
      <span class="mp-card-time" data-mp-card-time="${escapeHtml(url)}"></span>
    </div>`;
}

async function mpLoadLibrary(force = false) {
  if (MP.loading || (!force && MP.libAt && Date.now() - MP.libAt < 60000)) return MP.lib;
  MP.loading = true;
  try {
    const [mr, ar] = await Promise.all([apiFetch("/api/v1/music").catch(() => null), apiFetch("/api/v1/ai-gen").catch(() => null)]);
    const md = mr && mr.ok ? await mr.json().catch(() => ({})) : {};
    const ad = ar && ar.ok ? await ar.json().catch(() => ({})) : {};
    const out = [], seen = new Set();
    for (const t of md.tracks || []) {
      if (!t.url || seen.has(t.url)) continue;
      seen.add(t.url);
      out.push({ key: `t:${t.track_id}`, url: t.url, title: t.title || "Untitled song", by: t.profile_name ? `Made for ${t.profile_name}` : "Made by PixelBro",
        where: t.chat_title || "", poster: "", lyrics: t.lyrics || "", dur: Number(t.duration_sec) || 0, at: Number(t.created_at) || 0,
        findId: t.chat_title ? t.track_id : "" });
    }
    for (const c of ad.creations || []) {
      if (c.kind !== "song" || !c.url || seen.has(c.url)) continue;
      seen.add(c.url);
      out.push({ key: `g:${c.id}`, url: c.url, title: c.title || "Untitled song", by: "PixelBro's own", where: "Made in his free time",
        poster: c.poster_url || "", lyrics: c.lyrics || "", dur: Number(c.duration_sec) || 0, at: Number(c.created_at) || 0, findId: "" });
    }
    const at = (x) => (typeof x === "number" ? x : Date.parse(x) / 1000 || 0);
    MP.lib = out.sort((a, b) => at(b.at) - at(a.at));
    MP.libAt = Date.now();
  } finally { MP.loading = false; }
  return MP.lib;
}

function mpAudio() {
  if (MP.el) return MP.el;
  const a = document.createElement("audio");
  a.preload = "auto";
  a.id = "mp-audio";
  a.style.display = "none";
  document.body.appendChild(a);
  a.addEventListener("timeupdate", mpPaint);
  a.addEventListener("durationchange", mpRender);
  a.addEventListener("play", () => { MP.playing = true; MP.error = ""; mpRender(); });
  a.addEventListener("pause", () => { MP.playing = false; mpRender(); });
  a.addEventListener("waiting", () => { MP.buffering = true; mpRender(); });
  a.addEventListener("playing", () => { MP.buffering = false; mpRender(); });
  a.addEventListener("ended", () => { if (MP.repeat === "one") { a.currentTime = 0; a.play().catch(() => {}); } else mpNext(true); });
  a.addEventListener("error", () => { if (!a.getAttribute("src")) return; MP.buffering = false; MP.playing = false; MP.error = "This song couldn't be played"; mpRender(); });
  MP.el = a;
  return a;
}

function mpLoad(autoplay = true) {
  const s = mpCurrent(), a = mpAudio();
  if (!s) { mpStop(); return; }
  if (a.dataset.key !== s.key) { a.dataset.key = s.key; a.src = s.url; MP.buffering = true; MP.error = ""; }
  if (autoplay) {
    const pr = a.play();
    if (pr && pr.catch) pr.catch((e) => { MP.buffering = false; MP.playing = false; if (e && e.name !== "AbortError") MP.error = "Press play to start"; mpRender(); });
  }
  mpRender();
}
function mpShuffled(n, first) {
  const idx = [...Array(n).keys()].filter((i) => i !== first);
  for (let i = idx.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [idx[i], idx[j]] = [idx[j], idx[i]]; }
  return first == null || first < 0 ? idx : [first, ...idx];
}
function mpPlayList(list, start = 0, shuffle) {
  if (!list || !list.length) return;
  MP.queue = list.slice();
  if (shuffle != null) MP.shuffle = !!shuffle;
  const first = start < 0 ? Math.floor(Math.random() * list.length) : Math.min(start, list.length - 1);
  MP.order = MP.shuffle ? mpShuffled(list.length, first) : [...list.keys()];
  MP.pos = MP.shuffle ? 0 : first;
  mpLoad(true);
}
const mpLoose = (url, title, poster) => ({ key: `u:${url}`, url, title: title || "Song", by: "PixelBro", where: "", poster: poster || "", lyrics: "", dur: 0, at: 0, findId: "" });
/** A song shown somewhere else (a chat, the Gallery): played within the library when it's in it. */
async function mpPlayUrl(url, title, poster) {
  const cur = mpCurrent();
  if (cur && cur.url === url) { mpToggle(); return; }
  let lib = MP.lib;
  if (!lib.some((x) => x.url === url)) lib = await mpLoadLibrary(true).catch(() => MP.lib);
  const i = lib.findIndex((x) => x.url === url);
  if (i >= 0) mpPlayList(lib, i); else mpPlayList([mpLoose(url, title, poster)], 0);
}
function mpToggle() {
  if (!mpCurrent()) { if (MP.lib.length) mpPlayList(MP.lib, 0); return; }
  const a = mpAudio();
  if (a.paused) { if (!a.getAttribute("src")) mpLoad(true); else a.play().catch(() => {}); } else a.pause();
}
function mpNext(auto = false) {
  if (!MP.order.length) return;
  if (MP.pos < MP.order.length - 1) MP.pos++;
  else if (MP.repeat === "all" || !auto) { MP.pos = 0; if (MP.shuffle && MP.order.length > 2) MP.order = mpShuffled(MP.queue.length, -1); }
  else { const a = mpAudio(); a.pause(); a.currentTime = 0; mpRender(); return; }
  mpLoad(true);
}
function mpPrev() {
  const a = mpAudio();
  if ((a.currentTime || 0) > 3 || MP.pos <= 0) { a.currentTime = 0; if (a.paused) a.play().catch(() => {}); mpPaint(); return; }
  MP.pos--;
  mpLoad(true);
}
function mpSeek(frac) { const a = mpAudio(), d = mpDur(); if (d) a.currentTime = Math.max(0, Math.min(d - 0.2, frac * d)); mpPaint(); }
function mpSetShuffle(on) {
  const at = MP.order[MP.pos];
  MP.shuffle = !!on;
  if (MP.queue.length) { MP.order = on ? mpShuffled(MP.queue.length, at) : [...MP.queue.keys()]; MP.pos = on ? 0 : Math.max(0, at); }
  mpRender();
}
function mpPlayNext(s) {
  if (!mpCurrent()) { mpPlayList([s], 0); return; }
  MP.queue.push(s); MP.order.splice(MP.pos + 1, 0, MP.queue.length - 1);
  mpFlash(`“${s.title}” plays next`);
  mpRender();
}
function mpStop() {
  const a = mpAudio();
  a.pause(); MP.queue = []; MP.order = []; MP.pos = -1; MP.playing = false; MP.buffering = false; MP.error = "";
  a.removeAttribute("src"); delete a.dataset.key;
  try { a.load(); } catch (_) {}
  mpRender();
}
/** A song was deleted: out of the library and the queue (and stopped if it was playing). */
function mpForget(match) {
  MP.lib = MP.lib.filter((s) => !match(s.url));
  const cur = mpCurrent();
  if (cur && match(cur.url)) { mpStop(); return; }
  if (MP.queue.length) {
    const keep = MP.order.filter((i) => !match(MP.queue[i].url));
    const at = MP.order[MP.pos];
    MP.order = keep; MP.pos = Math.max(0, keep.indexOf(at));
  }
  mpRender();
}
let mpFlashTimer = 0;
function mpFlash(text) {
  const el = document.getElementById("mp-flash");
  if (!el) return;
  el.textContent = text; el.classList.add("show");
  clearTimeout(mpFlashTimer); mpFlashTimer = setTimeout(() => el.classList.remove("show"), 2200);
}

// Times and progress bars, four times a second, without rebuilding anything
function mpPaint() {
  const p = mpPct(), t = mpFmt(mpNow()), d = mpFmt(mpDur()), cur = mpCurrent();
  document.querySelectorAll("[data-mp-p]").forEach((el) => el.style.setProperty("--p", p));
  document.querySelectorAll("[data-mp-t]").forEach((el) => { if (el.textContent !== t) el.textContent = t; });
  document.querySelectorAll("[data-mp-d]").forEach((el) => { if (el.textContent !== d) el.textContent = d; });
  document.querySelectorAll("[data-mp-card-time]").forEach((el) => {
    const v = cur && el.getAttribute("data-mp-card-time") === cur.url ? `${t} / ${d}` : "";
    if (el.textContent !== v) el.textContent = v;
  });
  const ms = navigator.mediaSession;
  if (ms && ms.setPositionState && mpDur() && MP.el && !MP.el.paused) {
    try { ms.setPositionState({ duration: mpDur(), position: Math.min(mpDur(), mpNow()), playbackRate: 1 }); } catch (_) {}
  }
}

let mpMsKey = "", mpMsReady = false;
function mpSession() {
  const ms = navigator.mediaSession;
  if (!ms) return;
  const s = mpCurrent();
  try {
    if (!s) { ms.metadata = null; ms.playbackState = "none"; mpMsKey = ""; return; }
    if (mpMsKey !== s.key && typeof MediaMetadata !== "undefined") {
      mpMsKey = s.key;
      ms.metadata = new MediaMetadata({ title: s.title, artist: "PixelBro", album: s.where || "PixelBro's songs",
        artwork: s.poster ? [{ src: new URL(s.poster, location.href).href, sizes: "512x512" }] : [{ src: new URL("/static/icons/pixelbro-512.png", location.href).href, sizes: "512x512" }] });
    }
    ms.playbackState = MP.playing ? "playing" : "paused";
    if (!mpMsReady) {
      mpMsReady = true;
      const on = (k, f) => { try { ms.setActionHandler(k, f); } catch (_) {} };
      on("play", () => { const a = mpAudio(); if (a.getAttribute("src")) a.play().catch(() => {}); });
      on("pause", () => mpAudio().pause());
      on("previoustrack", mpPrev);
      on("nexttrack", () => mpNext());
      on("seekto", (d) => { if (d && d.seekTime != null) { mpAudio().currentTime = d.seekTime; mpPaint(); } });
    }
  } catch (_) {}
}

// ---------------------------------------------------------------- drawing
function mpSeekHtml(cls = "") {
  return `<div class="mp-seek ${cls}" data-mp-seek data-mp-p style="--p:${mpPct()}"><div class="mp-seek-track"><i class="mp-seek-fill"></i><i class="mp-seek-knob"></i></div></div>`;
}
function mpControlsHtml() {
  const rp = MP.repeat;
  return `<div class="mp-controls">
      <button type="button" class="mp-ctl${MP.shuffle ? " on" : ""}" data-mp-do="shuffle" title="${MP.shuffle ? "Shuffle is on" : "Shuffle"}">${MP_IC.shuffle}</button>
      <button type="button" class="mp-ctl big" data-mp-do="prev" title="Previous">${MP_IC.prev}</button>
      <button type="button" class="mp-ctl mp-play" data-mp-do="toggle" title="${MP.playing ? "Pause" : "Play"} (space)">${MP.playing ? MP_IC.pause : MP_IC.play}</button>
      <button type="button" class="mp-ctl big" data-mp-do="next" title="Next">${MP_IC.next}</button>
      <button type="button" class="mp-ctl${rp !== "off" ? " on" : ""}" data-mp-do="repeat" title="${rp === "one" ? "Repeating this song" : rp === "all" ? "Repeating all" : "Repeat"}">${MP_IC.repeat}${rp === "one" ? "<b>1</b>" : ""}</button>
    </div>`;
}
function mpRowHtml(s, i, list) {
  const cur = mpCurrent(), on = list === "lib" && cur && cur.url === s.url;
  const meta = [s.by, s.where, s.dur ? mpFmt(s.dur) : ""].filter(Boolean).map(escapeHtml).join(" · ");
  return `<div class="mp-row${on ? " on" : ""}" data-mp-row="${i}" data-mp-list="${list}">
      ${mpArt(s, "sm")}
      <div class="mp-row-text"><div class="mp-row-title">${on && MP.playing ? '<span class="mp-bars"><i></i><i></i><i></i></span>' : ""}${escapeHtml(s.title)}</div><div class="mp-row-sub">${meta}</div></div>
      <div class="mp-row-acts">
        ${s.findId ? `<button type="button" class="mp-mini-btn" data-find-kind="music" data-find-id="${escapeHtml(s.findId)}" title="Find in chat">Chat</button>` : ""}
        <button type="button" class="mp-mini-btn" data-mp-rownext="${i}" data-mp-list="${list}" title="Play next">${MP_IC.queue}</button>
      </div>
    </div>`;
}
function mpShownLib() {
  const q = MP.q.trim().toLowerCase();
  return q ? MP.lib.filter((s) => [s.title, s.by, s.where, s.lyrics].join(" ").toLowerCase().includes(q)) : MP.lib;
}
function mpRenderPage() {
  const page = document.getElementById("mp-page");
  if (!page || !document.getElementById("tab-music")?.classList.contains("active-tab")) return;
  const s = mpCurrent(), shown = mpShownLib(), up = mpUpNext();
  const badge = document.getElementById("mp-count-badge");
  if (badge) badge.textContent = `${MP.lib.length} SONG${MP.lib.length === 1 ? "" : "S"}`;
  const now = s
    ? `${mpArt(s, "big")}
       <div class="mp-now-title">${escapeHtml(s.title)}</div>
       <div class="mp-now-sub">${escapeHtml([s.by, s.where].filter(Boolean).join(" · "))}</div>
       ${MP.error ? `<div class="mp-error">${escapeHtml(MP.error)}</div>` : ""}
       ${mpSeekHtml()}
       <div class="mp-times"><span data-mp-t>${mpFmt(mpNow())}</span><span data-mp-d>${mpFmt(mpDur())}</span></div>
       ${mpControlsHtml()}
       ${s.lyrics ? `<details class="mp-lyrics"><summary>Lyrics</summary><pre>${escapeHtml(s.lyrics)}</pre></details>` : ""}`
    : `${mpArt(null, "big idle")}
       <div class="mp-now-title">Nothing playing</div>
       <div class="mp-now-sub">${MP.lib.length ? "Pick a song, or play them all." : "Songs PixelBro makes show up here."}</div>
       ${mpControlsHtml()}`;
  const list = MP.loading && !MP.lib.length
    ? `<div class="gallery-empty">Loading songs…</div>`
    : !MP.lib.length
    ? `<div class="gallery-empty">No songs yet. Ask PixelBro to "make a song about…" in chat.</div>`
    : !shown.length
    ? `<div class="gallery-empty">No songs match “${escapeHtml(MP.q)}”.</div>`
    : shown.map((x, i) => mpRowHtml(x, i, "lib")).join("");
  const focused = document.activeElement && document.activeElement.id === "mp-search";
  page.innerHTML = `
    <div class="mp-now glass-card">${now}</div>
    <div class="mp-side">
      ${up.length ? `<div class="mp-section"><div class="mp-head"><span>Up Next</span><button type="button" class="mp-link" data-mp-do="clear">Clear</button></div>
        <div class="mp-list">${up.slice(0, 30).map((x, i) => mpRowHtml(x, i, "up")).join("")}</div></div>` : ""}
      <div class="mp-section">
        <div class="mp-head"><span>All songs</span>
          <div class="mp-head-acts">
            <input type="search" id="mp-search" class="mp-search" placeholder="Search songs and lyrics" value="${escapeHtml(MP.q)}" autocomplete="off">
            <button type="button" class="btn-crimson mp-all" data-mp-do="all" ${MP.lib.length ? "" : "disabled"}>${MP_IC.play}<span>Play all</span></button>
            <button type="button" class="btn-outline mp-all" data-mp-do="shuffleall" ${MP.lib.length ? "" : "disabled"}>${MP_IC.shuffle}<span>Shuffle</span></button>
          </div>
        </div>
        <div class="mp-list">${list}</div>
      </div>
    </div>`;
  if (focused) { const f = document.getElementById("mp-search"); f.focus(); f.setSelectionRange(f.value.length, f.value.length); }
}
function mpRenderMini() {
  const el = document.getElementById("mp-mini");
  if (!el) return;
  const s = mpCurrent();
  const onPage = document.getElementById("tab-music")?.classList.contains("active-tab");
  document.body.classList.toggle("has-mp-mini", !!s && !onPage);
  el.hidden = !s || onPage;
  if (!s) { el.innerHTML = ""; return; }
  el.innerHTML = `<div class="mp-mini-in">
      <button type="button" class="mp-mini-open" data-mp-do="open" title="Open the player">${mpArt(s, "xs")}
        <span class="mp-mini-text"><span class="mp-mini-title">${escapeHtml(s.title)}</span><span class="mp-mini-sub">${escapeHtml(MP.error || s.by)}</span></span></button>
      <button type="button" class="mp-ctl sm" data-mp-do="prev" title="Previous">${MP_IC.prev}</button>
      <button type="button" class="mp-ctl sm mp-play" data-mp-do="toggle" title="${MP.playing ? "Pause" : "Play"}">${MP.playing ? MP_IC.pause : MP_IC.play}</button>
      <button type="button" class="mp-ctl sm" data-mp-do="next" title="Next">${MP_IC.next}</button>
      <button type="button" class="mp-ctl sm mp-x" data-mp-do="stop" title="Stop and close">${MP_IC.close}</button>
      ${mpSeekHtml("mini")}
    </div>`;
}
function mpRenderCards() {
  const cur = mpCurrent();
  document.querySelectorAll(".mp-card-play[data-mp-url]").forEach((b) => {
    const on = !!cur && cur.url === b.getAttribute("data-mp-url") && MP.playing;
    if (b.classList.contains("on") === on && b.dataset.drawn) return;
    b.dataset.drawn = "1";
    b.classList.toggle("on", on);
    b.querySelector(".mp-ic").innerHTML = on ? MP_IC.pause : MP_IC.play;
    b.querySelector(".mp-lbl").textContent = on ? "Pause" : "Play";
  });
}
function mpRender() {
  mpRenderPage();
  mpRenderMini();
  mpRenderCards();
  document.querySelectorAll('[data-tab="tab-music"], [data-remote-tab="tab-music"]').forEach((b) => b.classList.toggle("mp-playing", MP.playing));
  mpPaint();
  mpSession();
}

async function loadMusicPlayer() {
  mpRender();
  await mpLoadLibrary().catch(() => {});
  mpRender();
}

function initMusicPlayer() {
  mpAudio();
  const seekAt = (el, e) => { const r = el.getBoundingClientRect(); return Math.max(0, Math.min(1, (e.clientX - r.left) / Math.max(1, r.width))); };
  let seekEl = null;
  document.addEventListener("pointerdown", (e) => {
    const el = e.target.closest("[data-mp-seek]");
    if (!el || !mpCurrent()) return;
    seekEl = el; MP.drag = seekAt(el, e); el.classList.add("dragging"); mpPaint();
    e.preventDefault();
  });
  document.addEventListener("pointermove", (e) => { if (seekEl) { MP.drag = seekAt(seekEl, e); mpPaint(); } });
  const endSeek = (e) => { if (!seekEl) return; const f = seekAt(seekEl, e); seekEl.classList.remove("dragging"); seekEl = null; MP.drag = null; mpSeek(f); };
  document.addEventListener("pointerup", endSeek);
  document.addEventListener("pointercancel", () => { if (seekEl) { seekEl.classList.remove("dragging"); seekEl = null; MP.drag = null; mpPaint(); } });

  document.addEventListener("click", (e) => {
    const card = e.target.closest("[data-mp-act][data-mp-url]");
    if (card) {
      e.preventDefault();
      const url = card.getAttribute("data-mp-url"), title = card.getAttribute("data-mp-title"), poster = card.getAttribute("data-mp-poster") || "";
      if (card.dataset.mpAct === "next") {
        const s = MP.lib.find((x) => x.url === url) || mpLoose(url, title, poster);
        mpPlayNext(s);
      } else mpPlayUrl(url, title, poster);
      return;
    }
    if (e.target.closest("[data-find-kind]")) return;   // "Chat" on a row: findInChat handles it
    const nx = e.target.closest("[data-mp-rownext]");
    if (nx) {
      const i = +nx.dataset.mpRownext, s = nx.dataset.mpList === "up" ? mpUpNext()[i] : mpShownLib()[i];
      if (s) mpPlayNext(s);
      return;
    }
    const row = e.target.closest("[data-mp-row]");
    if (row) {
      const i = +row.dataset.mpRow;
      if (row.dataset.mpList === "up") { MP.pos += i + 1; mpLoad(true); }
      else { const list = mpShownLib(); if (mpCurrent()?.url === list[i]?.url) mpToggle(); else mpPlayList(list, i); }
      return;
    }
    const b = e.target.closest("[data-mp-do]");
    if (!b) return;
    const d = b.dataset.mpDo;
    if (d === "toggle") mpToggle();
    else if (d === "prev") mpPrev();
    else if (d === "next") mpNext();
    else if (d === "shuffle") mpSetShuffle(!MP.shuffle);
    else if (d === "repeat") { MP.repeat = MP.repeat === "off" ? "all" : MP.repeat === "all" ? "one" : "off"; mpRender(); }
    else if (d === "all") mpPlayList(mpShownLib(), 0, false);
    else if (d === "shuffleall") mpPlayList(mpShownLib(), -1, true);
    else if (d === "clear") { MP.order = MP.order.slice(0, MP.pos + 1); mpRender(); }
    else if (d === "stop") mpStop();
    else if (d === "open") switchTab("tab-music");
  });
  document.addEventListener("input", (e) => { if (e.target.id === "mp-search") { MP.q = e.target.value; mpRenderPage(); } });
  // Any other sound on the page (an uploaded file, a video) pauses the player, so only one thing plays at a time
  document.addEventListener("play", (e) => {
    const t = e.target;
    if (t !== MP.el && (t instanceof HTMLMediaElement) && MP.el && !MP.el.paused) MP.el.pause();
  }, true);
  // Space plays and pauses on the Music page; the media keys work everywhere (Media Session)
  document.addEventListener("keydown", (e) => {
    if (e.code !== "Space" || e.repeat || e.metaKey || e.ctrlKey || e.altKey) return;
    if (!document.getElementById("tab-music")?.classList.contains("active-tab")) return;
    if (e.target.closest("input, textarea, select, button, [contenteditable]")) return;
    e.preventDefault(); mpToggle();
  });
  // Song cards drawn later (new chat messages, the Gallery) show the right Play / Pause straight away
  new MutationObserver(() => { if (mpCurrent()) mpRenderCards(); }).observe(document.body, { childList: true, subtree: true });
  mpLoadLibrary().catch(() => {});
  mpRender();
}
