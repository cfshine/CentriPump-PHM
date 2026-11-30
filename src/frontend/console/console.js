import { applyGlobalTheme } from "/themes.js";

const THEME_STORAGE_KEY = "phm.console.theme.v1";
const SOUND_STORAGE_KEY = "phm.console.sound.v1";

const SOURCE_LABELS = {
  SCADA_MONITOR: "系统自动报警",
  MANUAL_SAFETY: "安全员上报",
  SUPERVISORY_SYSTEM: "外部系统上报",
};

const FRESHNESS_LABELS = {
  ONLINE: { text: "实时在线", dot: "online" },
  DELAYED: { text: "数据延迟", dot: "warn" },
  SILENT: { text: "静默无流", dot: "" },
  NO_DATA: { text: "待接入", dot: "" },
};

/* ---------------- 主题与声音偏好 ---------------- */
let themeState = { mode: "light" };
try {
  const saved = JSON.parse(localStorage.getItem(THEME_STORAGE_KEY) || "{}");
  if (saved.mode === "dark" || saved.mode === "light") themeState.mode = saved.mode;
} catch { /* ignore */ }
applyGlobalTheme(themeState.mode);

let soundEnabled = false;
try {
  soundEnabled = localStorage.getItem(SOUND_STORAGE_KEY) === "1";
} catch { soundEnabled = false; }

/* ---------------- 全局状态 ---------------- */
const appState = {
  activeView: "tickets", // tickets | devices | settings
  activeSettingsTab: "datasource", // datasource | mobile | assistant
  includeResolved: false,
  selectedDeviceId: "",
  userPickedDevice: false,
  channelGroup: "all",
  keyVisible: false,
  devices: [],
  realDevices: [],
  alerts: { critical_count: 0, warning_count: 0, active_total: 0, held_count: 0, items: [] },
  settings: {
    data_source_mode: "REAL",
    default_window_minutes: 15,
    sim_port_start: 8768,
    sim_port_end: 8778,
    sim_url: "",
    sim_online: false,
    real_interface: { db_url: "", db_table: "scada_telemetry", db_interval_sec: 5, http_url: "", http_auth_header: "Authorization", http_auth_token: "", http_poll_sec: 5, http_enabled: false },
  },
  channelSchemas: [],
  simWidgetOpen: false,
  woDrafts: {},
  connection: null,
  sessions: [],
  assistant: null,
  llm: null,
  selectedLlmProvider: "",
  llmFormDirty: false,
  llmKeyVisible: false,
  archives: [],
  latestThresholds: {},
  seenAlertIds: new Set(),
  initialLoaded: false,
  activeMetricsKey: "",
};

const chartStates = new Map();

function getDefaultWindowMinutes() {
  const m = Number(appState.settings?.default_window_minutes || 15);
  return Number.isFinite(m) ? Math.max(1, Math.min(1440, Math.round(m))) : 15;
}

function getDefaultSpanMs() {
  return getDefaultWindowMinutes() * 60_000;
}

function renderChannelFilterButtons() {
  const schemas = appState.channelSchemas || [];
  const hasDevices = (appState.devices || []).length > 0;
  channelFilterGroup.hidden = !hasDevices || schemas.length === 0;
  chartsResetLiveBtn.hidden = !hasDevices || schemas.length === 0;
  if (channelFilterGroup.hidden) {
    channelFilterGroup.replaceChildren();
    return;
  }
  const groups = [];
  for (const ch of schemas) {
    const g = ch.group || "默认";
    if (!groups.includes(g)) groups.push(g);
  }
  if (appState.channelGroup !== "all" && !groups.includes(appState.channelGroup)) {
    appState.channelGroup = "all";
  }
  const defs = [{ id: "all", label: schemas.length > 0 ? `全部 ${schemas.length} 通道` : "全部通道" }, ...groups.map((g) => ({ id: g, label: g }))];
  channelFilterGroup.replaceChildren(
    ...defs.map((d) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chip";
      btn.dataset.chgroup = d.id;
      btn.setAttribute("aria-pressed", String(appState.channelGroup === d.id));
      btn.textContent = d.label;
      return btn;
    })
  );
}

function syncChannelSchemas(schemas) {
  if (!Array.isArray(schemas) || schemas.length === 0) return false;
  const prevKeys = appState.channelSchemas.map((c) => c.key).join("|");
  const nextKeys = schemas.map((c) => c.key).join("|");
  appState.channelSchemas = schemas;

  const keepKeys = new Set(schemas.map((c) => c.key));
  for (const existingKey of Array.from(chartStates.keys())) {
    if (!keepKeys.has(existingKey)) {
      const old = chartStates.get(existingKey);
      if (old?.fetchTimer) clearTimeout(old.fetchTimer);
      chartStates.delete(existingKey);
    }
  }

  for (const ch of schemas) {
    const prev = chartStates.get(ch.key);
    const meta = {
      key: ch.key,
      title: ch.label || ch.key,
      unit: ch.unit || "",
      group: ch.group || "默认",
      color: ch.color || "#255482",
      minSpan: Number(ch.min_span || 2),
      dec: Number.isFinite(Number(ch.decimals)) ? Number(ch.decimals) : 2,
      danger_zones: ch.danger_zones || { direction: "high", warn: null, trip: null },
      metrics_spec: Array.isArray(ch.metrics_spec) ? ch.metrics_spec : [],
    };
    if (prev) {
      Object.assign(prev, meta);
    } else {
      chartStates.set(ch.key, {
        ...meta,
        followLive: true,
        spanMs: getDefaultSpanMs(),
        viewStartMs: 0,
        viewEndMs: 0,
        earliestMs: 0,
        latestMs: 0,
        liveLagMs: 0,
        prefetching: false,
        axisPinnedRight: true,
        axisRatio: 1.0,
        axisMs: 0,
        yBounds: null,
        points: [],
        thresholds: {},
        fetchTimer: null,
      });
    }
  }

  if (prevKeys !== nextKeys) {
    renderChannelFilterButtons();
    if (appState.activeView === "devices") buildChartsGrid();
  }
  return prevKeys !== nextKeys;
}

let activeEventSource = null;
let streamDeviceId = "";

/* ---------------- DOM 引用 ---------------- */
const versionEl = document.getElementById("console-version");
const navAlertBadge = document.getElementById("nav-alert-badge");
const navTabs = Array.from(document.querySelectorAll(".top-tab[data-view]"));
const panes = {
  tickets: document.getElementById("pane-tickets"),
  devices: document.getElementById("pane-devices"),
  settings: document.getElementById("pane-settings"),
};

const topbarSourcePill = document.getElementById("topbar-source-pill");
const soundToggleBtn = document.getElementById("sound-toggle-btn");
const themeToggleBtn = document.getElementById("theme-toggle-btn");

const ticketsStatusPill = document.getElementById("tickets-status-pill");
const toggleResolvedBtn = document.getElementById("toggle-resolved-btn");
const openReportBtn = document.getElementById("open-report-btn");
const ticketsTable = document.getElementById("tickets-table");
const ticketsThead = document.getElementById("tickets-thead");
const ticketsTbody = document.getElementById("tickets-tbody");
const ticketsEmpty = document.getElementById("tickets-empty");

const deviceDot = document.getElementById("device-dot");
const deviceSelect = document.getElementById("device-select");
const deviceLiveReadout = document.getElementById("device-live-readout");
const channelFilterGroup = document.getElementById("scada-channel-filters");
const chartsResetLiveBtn = document.getElementById("charts-reset-live-btn");
const deviceChartsGrid = document.getElementById("device-charts-grid");

const settingsTabs = document.getElementById("settings-tabs");
const settingsSubpanes = Array.from(document.querySelectorAll(".settings-subpane[data-stab]"));
const datasourceModeSwitch = document.getElementById("datasource-mode-switch");
const datasourceMsg = document.getElementById("datasource-msg");
const defaultWindowPresets = document.getElementById("default-window-presets");
const defaultWindowMinutes = document.getElementById("default-window-minutes");
const saveDisplaySettingsBtn = document.getElementById("save-display-settings-btn");
const displaySettingsMsg = document.getElementById("display-settings-msg");
const realInterfacePanel = document.getElementById("real-interface-panel");
const simConnectBox = document.getElementById("sim-connect-box");

const simFloatingWidget = document.getElementById("sim-floating-widget");
const simwPanel = document.getElementById("simw-panel");
const simwFab = document.getElementById("simw-fab");
const simwFabDot = document.getElementById("simw-fab-dot");
const simwCloseBtn = document.getElementById("simw-close-btn");
const simwBody = document.getElementById("simw-body");
const simwScenarioChips = document.getElementById("simw-scenario-chips");
const simwSisChips = document.getElementById("simw-sis-chips");
const simwActiveSis = document.getElementById("simw-active-sis");
const simwResetBtn = document.getElementById("simw-reset-btn");
const simwMsg = document.getElementById("simw-msg");

const realDbUrl = document.getElementById("real-db-url");
const realDbTable = document.getElementById("real-db-table");
const realDbInterval = document.getElementById("real-db-interval");
const realDbProbeBtn = document.getElementById("real-db-probe-btn");
const realDbImportBtn = document.getElementById("real-db-import-btn");
const realDbProbeBox = document.getElementById("real-db-probe-box");

const realHttpUrl = document.getElementById("real-http-url");
const realHttpHeader = document.getElementById("real-http-header");
const realHttpToken = document.getElementById("real-http-token");
const realHttpPollSec = document.getElementById("real-http-poll-sec");
const realHttpEnabled = document.getElementById("real-http-enabled");
const realHttpSaveBtn = document.getElementById("real-http-save-btn");
const realHttpStatus = document.getElementById("real-http-status");

const simPortStart = document.getElementById("sim-port-start");
const simPortEnd = document.getElementById("sim-port-end");
const scanSimBtn = document.getElementById("scan-sim-btn");
const simStatusCard = document.getElementById("sim-status-card");
const syncAllDevicesBtn = document.getElementById("sync-all-devices-btn");
const addDeviceBtn = document.getElementById("add-device-btn");
const regDevicesTable = document.getElementById("reg-devices-table");
const regDevicesTbody = document.getElementById("reg-devices-tbody");
const regDevicesEmpty = document.getElementById("reg-devices-empty");

const pairQrBox = document.getElementById("pair-qr-box");
const apkQrBox = document.getElementById("apk-qr-box");
const apkQrCaption = document.getElementById("apk-qr-caption");
const lanKvList = document.getElementById("lan-kv-list");
const toggleKeyBtn = document.getElementById("toggle-key-btn");
const copyPairBtn = document.getElementById("copy-pair-btn");
const openRotateBtn = document.getElementById("open-rotate-dialog-btn");
const pruneSessionsBtn = document.getElementById("prune-sessions-btn");
const sessionsTable = document.getElementById("sessions-table");
const sessionsTbody = document.getElementById("sessions-tbody");
const sessionsEmpty = document.getElementById("sessions-empty");

const assistantKvList = document.getElementById("assistant-kv-list");
const exportLogsBtn = document.getElementById("export-logs-btn");
const llmActivePill = document.getElementById("llm-active-pill");
const llmProviderChips = document.getElementById("llm-provider-chips");
const llmProviderForm = document.getElementById("llm-provider-form");
const llmBaseUrlInput = document.getElementById("llm-base-url");
const llmApiKeyLabel = document.getElementById("llm-api-key-label");
const llmApiKeyInput = document.getElementById("llm-api-key");
const llmKeyToggleBtn = document.getElementById("llm-key-toggle");
const llmModelInput = document.getElementById("llm-model");
const llmModelOptions = document.getElementById("llm-model-options");
const llmVisionModelInput = document.getElementById("llm-vision-model");
const llmVisionOptions = document.getElementById("llm-vision-options");
const llmSaveActivateBtn = document.getElementById("llm-save-activate-btn");
const llmSaveOnlyBtn = document.getElementById("llm-save-only-btn");
const llmTestBtn = document.getElementById("llm-test-btn");
const llmResetUrlBtn = document.getElementById("llm-reset-url-btn");
const llmClearKeyBtn = document.getElementById("llm-clear-key-btn");
const llmConfigMsg = document.getElementById("llm-config-msg");
const archivesTable = document.getElementById("archives-table");
const archivesTbody = document.getElementById("archives-tbody");
const archivesEmpty = document.getElementById("archives-empty");

const chartContextMenu = document.getElementById("chart-context-menu");
const cmDialog = document.getElementById("channel-metrics-dialog");
const cmTitle = document.getElementById("cm-title");
const cmRangeLabel = document.getElementById("cm-range-label");
const cmGrid = document.getElementById("cm-grid");
const closeCmBtn = document.getElementById("close-cm-btn");

const reportDialog = document.getElementById("report-dialog");
const closeReportBtn = document.getElementById("close-report-btn");
const cancelReportBtn = document.getElementById("cancel-report-btn");
const reportForm = document.getElementById("report-form");
const repDevice = document.getElementById("rep-device");
const repSeverity = document.getElementById("rep-severity");
const repReporter = document.getElementById("rep-reporter");
const repTitle = document.getElementById("rep-title");
const repDetail = document.getElementById("rep-detail");
const reportError = document.getElementById("report-error");
const knownDeviceOptions = document.getElementById("known-device-options");

const devRegDialog = document.getElementById("device-reg-dialog");
const closeDevRegBtn = document.getElementById("close-devreg-btn");
const cancelDevRegBtn = document.getElementById("cancel-devreg-btn");
const devRegForm = document.getElementById("device-reg-form");
const regDeviceId = document.getElementById("reg-device-id");
const regDisplayName = document.getElementById("reg-display-name");
const regLocation = document.getElementById("reg-location");
const regOpMode = document.getElementById("reg-op-mode");
const regSourceUrl = document.getElementById("reg-source-url");
const regSourceTable = document.getElementById("reg-source-table");
const regSyncInterval = document.getElementById("reg-sync-interval");
const regSyncEnabled = document.getElementById("reg-sync-enabled");
const testDbConnBtn = document.getElementById("test-db-conn-btn");
const testDbStatus = document.getElementById("test-db-status");
const devRegError = document.getElementById("devreg-error");

const rotateDialog = document.getElementById("rotate-dialog");
const closeRotateBtn = document.getElementById("close-rotate-btn");
const cancelRotateBtn = document.getElementById("cancel-rotate-btn");
const customKeyInput = document.getElementById("custom-key-input");
const rotateError = document.getElementById("rotate-error");
const confirmRotateBtn = document.getElementById("confirm-rotate-btn");

const archiveDetailDialog = document.getElementById("archive-detail-dialog");
const closeArcDetBtn = document.getElementById("close-arcdet-btn");
const archiveDetailBody = document.getElementById("archive-detail-body");

/* ---------------- 基础工具 ---------------- */
function consoleFetch(url, options = {}) {
  const headers = new Headers(options.headers || {});
  headers.set("X-PHM-Console", "1");
  return fetch(url, { ...options, headers });
}

function el(tag, className = "", text = "") {
  const n = document.createElement(tag);
  if (className) n.className = className;
  if (text !== "") n.textContent = text;
  return n;
}

function parseNaiveMs(iso) {
  if (!iso) return NaN;
  const s = String(iso).trim().replace(" ", "T");
  const m = s.match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?/);
  if (!m) return NaN;
  return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4]), Number(m[5]), Number(m[6] || "0")).getTime();
}

function formatMsLocal(ms) {
  if (!Number.isFinite(ms)) return "";
  const d = new Date(ms);
  const p = (v) => String(v).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function formatShortTime(ms) {
  if (!Number.isFinite(ms)) return "—";
  const d = new Date(ms);
  const p = (v) => String(v).padStart(2, "0");
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function syncHeaderControls() {
  themeToggleBtn.textContent = themeState.mode === "dark" ? "浅色" : "深色";
  themeToggleBtn.setAttribute("aria-pressed", String(themeState.mode === "dark"));
  soundToggleBtn.textContent = soundEnabled ? "声音开" : "声音关";
  soundToggleBtn.setAttribute("aria-pressed", String(soundEnabled));

  const ds = appState.settings || {};
  const isSim = ds.data_source_mode === "SIMULATOR";
  topbarSourcePill.dataset.mode = isSim ? "SIMULATOR" : "REAL";
  if (isSim) {
    const port = (ds.sim_url || "").match(/:(\d+)/)?.[1] || "8769";
    topbarSourcePill.textContent = ds.sim_online ? `测试 :${port}` : "测试(离线)";
  } else {
    topbarSourcePill.textContent = "真实接口";
  }
  renderSimFloatingWidget();
}

function playAlertChime() {
  if (!soundEnabled) return;
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return;
    const ctx = new Ctx();
    const now = ctx.currentTime;
    for (const [freq, off] of [[880, 0], [660, 0.14]]) {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.08, now + off);
      gain.gain.exponentialRampToValueAtTime(0.001, now + off + 0.12);
      osc.connect(gain).connect(ctx.destination);
      osc.start(now + off);
      osc.stop(now + off + 0.13);
    }
    setTimeout(() => ctx.close().catch(() => {}), 450);
  } catch { /* ignore */ }
}

/* ---------------- 视图切换 ---------------- */
function closeDeviceStream() {
  if (activeEventSource) {
    activeEventSource.close();
    activeEventSource = null;
  }
  streamDeviceId = "";
}

function switchView(nextView) {
  appState.activeView = nextView;
  for (const tab of navTabs) {
    if (tab.dataset.view === nextView) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
  for (const [k, pane] of Object.entries(panes)) {
    pane.hidden = k !== nextView;
  }
  hideContextMenu();
  if (nextView !== "devices") {
    closeDeviceStream();
    if (cmDialog.open) cmDialog.close();
  }
  if (nextView === "tickets") {
    refreshTickets();
  } else if (nextView === "devices") {
    buildChartsGrid();
    initDeviceHistoryAndStream();
  } else if (nextView === "settings") {
    refreshSettings();
  }
}

function switchSettingsTab(nextTab) {
  appState.activeSettingsTab = nextTab;
  for (const b of settingsTabs.querySelectorAll("button[data-stab]")) {
    b.setAttribute("aria-selected", String(b.dataset.stab === nextTab));
  }
  for (const sp of settingsSubpanes) {
    sp.hidden = sp.dataset.stab !== nextTab;
  }
  if (nextTab === "assistant") {
    refreshArchives();
  }
}

navTabs.forEach((b) => b.addEventListener("click", () => switchView(b.dataset.view)));
topbarSourcePill.addEventListener("click", () => {
  switchView("settings");
  switchSettingsTab("datasource");
});
settingsTabs.addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-stab]");
  if (b) switchSettingsTab(b.dataset.stab);
});

themeToggleBtn.addEventListener("click", () => {
  themeState.mode = themeState.mode === "dark" ? "light" : "dark";
  applyGlobalTheme(themeState.mode);
  try { localStorage.setItem(THEME_STORAGE_KEY, JSON.stringify(themeState)); } catch { /* ignore */ }
  syncHeaderControls();
  renderAllChartCanvases();
});

soundToggleBtn.addEventListener("click", () => {
  soundEnabled = !soundEnabled;
  try { localStorage.setItem(SOUND_STORAGE_KEY, soundEnabled ? "1" : "0"); } catch { /* ignore */ }
  syncHeaderControls();
});

/* ==================== 界面 1：工单 ==================== */
function renderTickets(opts = {}) {
  const payload = appState.alerts || { critical_count: 0, warning_count: 0, active_total: 0, held_count: 0, items: [] };
  const activeTotal = Number(payload.active_total || 0);
  const heldCount = Number(payload.held_count || 0);

  navAlertBadge.textContent = String(activeTotal);
  navAlertBadge.hidden = activeTotal === 0;

  if (activeTotal === 0 && heldCount === 0) {
    ticketsStatusPill.hidden = true;
  } else {
    ticketsStatusPill.hidden = false;
    ticketsStatusPill.textContent = heldCount > 0 ? `待处理 ${activeTotal} · 屏蔽 ${heldCount}` : `待处理 ${activeTotal}`;
    ticketsStatusPill.className = activeTotal > 0 ? "status-pill tag-critical num" : "status-pill tag-muted num";
  }

  const schema = payload.schema || {};
  const cols = Array.isArray(schema.columns) && schema.columns.length > 0
    ? schema.columns
    : [
        { key: "device", label: "设备信息" },
        { key: "location", label: "位置信息" },
        { key: "severity", label: "严重程度" },
        { key: "category", label: "错误分类 / 现象" },
        { key: "reporter", label: "上报者" },
        { key: "status", label: "状态" },
        { key: "actions", label: "操作" },
      ];
  if (schema.empty_title) {
    const tEl = ticketsEmpty.querySelector("strong");
    if (tEl) tEl.textContent = schema.empty_title;
  }
  if (schema.empty_hint) {
    const hEl = ticketsEmpty.querySelector("span");
    if (hEl) hEl.textContent = schema.empty_hint;
  }
  if (ticketsThead) {
    const headTr = document.createElement("tr");
    cols.forEach((c) => headTr.appendChild(el("th", "", c.label || c.key)));
    ticketsThead.replaceChildren(headTr);
  }

  const items = payload.items || [];
  ticketsTable.hidden = items.length === 0;
  ticketsEmpty.hidden = items.length > 0;

  // 若用户正在表内编辑工单号输入框，保留焦点与草稿待提交，切勿阻断按钮点击后的即时刷新
  const ae = document.activeElement;
  const isEditingField = Boolean(
    ae && ticketsTbody.contains(ae) && ["INPUT", "TEXTAREA", "SELECT"].includes(ae.tagName)
  );
  if (!opts.force && isEditingField) {
    return;
  }

  ticketsTbody.replaceChildren(
    ...items.map((item) => {
      const tr = document.createElement("tr");
      const isHeld = item.status === "MAINTENANCE_HOLD";
      const isResolved = item.status === "RESOLVED";
      const acts = item.available_actions || {
        can_hold: !isResolved,
        can_clear_by_wo: !isResolved && item.source !== "SCADA_MONITOR",
      };
      if (isHeld) tr.className = "row-shielded";

      const renderCell = (colKey) => {
        if (colKey === "device") {
          const td = document.createElement("td");
          const devBtn = el("button", "link-btn num", item.device_display_name || item.device_id);
          devBtn.type = "button";
          devBtn.addEventListener("click", () => {
            appState.selectedDeviceId = item.device_id;
            appState.userPickedDevice = true;
            switchView("devices");
          });
          td.append(devBtn, el("div", "muted num", item.device_id));
          return td;
        }
        if (colKey === "location") return el("td", "", item.device_location || "—");
        if (colKey === "severity") {
          const td = document.createElement("td");
          td.appendChild(
            el("span", `tag-pill ${item.severity === "CRITICAL" ? "tag-critical" : "tag-warning"}`, item.severity === "CRITICAL" ? "严重" : "警告")
          );
          return td;
        }
        if (colKey === "category") {
          const td = document.createElement("td");
          td.append(el("div", "", item.error_category || "设备运行异常"), el("div", "muted", item.title || ""));
          return td;
        }
        if (colKey === "reporter") {
          const td = document.createElement("td");
          td.append(el("div", "", item.reporter || "—"), el("div", "muted", SOURCE_LABELS[item.source] || item.source));
          return td;
        }
        if (colKey === "status") {
          const td = document.createElement("td");
          if (isResolved) {
            td.appendChild(el("span", "tag-pill tag-ok", `已消除${item.work_order_id ? ` (${item.work_order_id})` : ""}`));
          } else if (isHeld) {
            td.appendChild(el("span", "tag-pill tag-muted", "待维修"));
          } else if (acts.auto_clear_on_recover || item.source === "SCADA_MONITOR") {
            td.appendChild(el("span", "tag-pill tag-critical", "系统报警"));
          } else {
            td.appendChild(el("span", "tag-pill tag-warning", "待处理"));
          }
          return td;
        }
        if (colKey === "actions") {
          const td = document.createElement("td");
          if (!isResolved && (acts.can_hold || acts.can_clear_by_wo)) {
            const wrap = el("div", "toolbar-actions");
            if (acts.can_hold) {
              const holdBtn = el("button", "btn-secondary btn-sm", isHeld ? "解除屏蔽" : "待维修");
              holdBtn.type = "button";
              holdBtn.addEventListener("click", async () => {
                await updateIncidentStatus(
                  item.incident_id,
                  {
                    status: isHeld ? "OPEN" : "MAINTENANCE_HOLD",
                    note: isHeld ? "解除待维修屏蔽" : "挂起待维修并屏蔽同类报警",
                  },
                  holdBtn
                );
              });
              wrap.appendChild(holdBtn);
            }
            if (acts.can_clear_by_wo) {
              const resolveBox = el("div", "inline-resolve-group");
              const woInput = document.createElement("input");
              woInput.type = "text";
              woInput.className = "wo-inline-input num";
              woInput.placeholder = "填入工单号";
              woInput.value = appState.woDrafts[item.incident_id] ?? item.work_order_id ?? "";
              woInput.addEventListener("input", () => {
                appState.woDrafts[item.incident_id] = woInput.value;
              });
              const clearBtn = el("button", "btn-primary btn-sm", "清除");
              clearBtn.type = "button";
              clearBtn.addEventListener("click", async () => {
                const wo = woInput.value.trim();
                if (!wo) {
                  woInput.focus();
                  woInput.style.borderColor = "var(--danger)";
                  return;
                }
                delete appState.woDrafts[item.incident_id];
                await updateIncidentStatus(
                  item.incident_id,
                  {
                    status: "RESOLVED",
                    work_order_id: wo,
                    note: `凭工单 ${wo} 清除报警`,
                  },
                  clearBtn
                );
              });
              resolveBox.append(woInput, clearBtn);
              wrap.appendChild(resolveBox);
            }
            td.appendChild(wrap);
          } else {
            td.appendChild(el("span", "muted", item.resolution_note || "已完成"));
          }
          return td;
        }
        return el("td", "", String(item[colKey] ?? "—"));
      };

      tr.append(...cols.map((c) => renderCell(c.key)));
      return tr;
    })
  );
}

async function updateIncidentStatus(incidentId, payload, triggerBtn = null) {
  if (triggerBtn) triggerBtn.disabled = true;
  try {
    const res = await consoleFetch(
      `/api/console/incidents/${encodeURIComponent(incidentId)}/status?include_resolved=${appState.includeResolved}`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      }
    );
    if (res.ok) {
      const data = await res.json();
      if (document.activeElement && ticketsTbody.contains(document.activeElement)) {
        document.activeElement.blur();
      }
      applyAlertsPayload(data.alerts, { force: true });
    }
  } finally {
    if (triggerBtn && triggerBtn.isConnected) triggerBtn.disabled = false;
  }
}

function applyAlertsPayload(alerts, opts = {}) {
  if (!alerts) return;
  appState.alerts = alerts;
  const activeIds = (alerts.items || [])
    .filter((i) => i.status !== "RESOLVED" && i.status !== "MAINTENANCE_HOLD")
    .map((i) => i.incident_id);
  const hasNew = activeIds.some((id) => !appState.seenAlertIds.has(id));
  if (appState.initialLoaded && hasNew) {
    playAlertChime();
  }
  activeIds.forEach((id) => appState.seenAlertIds.add(id));
  appState.initialLoaded = true;
  renderTickets(opts);
}

async function refreshTickets(opts = {}) {
  try {
    const res = await consoleFetch(`/api/console/alerts?include_resolved=${appState.includeResolved}`);
    if (res.ok) {
      applyAlertsPayload(await res.json(), opts);
    }
  } catch { /* ignore */ }
}

function syncToggleResolvedBtn() {
  toggleResolvedBtn.setAttribute("aria-pressed", String(appState.includeResolved));
  toggleResolvedBtn.textContent = appState.includeResolved ? "✓ 含已消除" : "含已消除";
}

toggleResolvedBtn.addEventListener("click", () => {
  appState.includeResolved = !appState.includeResolved;
  syncToggleResolvedBtn();
  refreshTickets({ force: true });
});
syncToggleResolvedBtn();

openReportBtn.addEventListener("click", () => {
  reportError.hidden = true;
  if (!repDevice.value.trim() && appState.devices.length > 0) {
    repDevice.value = appState.selectedDeviceId || appState.devices[0].device_id;
  }
  repTitle.value = "";
  repDetail.value = "";
  reportDialog.showModal();
});
closeReportBtn.addEventListener("click", () => reportDialog.close());
cancelReportBtn.addEventListener("click", () => reportDialog.close());

reportForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  reportError.hidden = true;
  const res = await consoleFetch(`/api/console/incidents?include_resolved=${appState.includeResolved}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      device_id: repDevice.value.trim(),
      severity: repSeverity.value,
      title: repTitle.value.trim(),
      detail: repDetail.value.trim(),
      reporter: repReporter.value.trim() || "值班安全员",
      source: "MANUAL_SAFETY",
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    reportError.textContent = err.detail || "上报失败";
    reportError.hidden = false;
    return;
  }
  const data = await res.json();
  applyAlertsPayload(data.alerts, { force: true });
  reportDialog.close();
});

/* ==================== 界面 2：设备（首次拉历史 + SSE 1s 进一点退一点 + 可拖演化轴 + 实时计算指标） ==================== */
function getVisibleChannels() {
  const all = appState.channelSchemas || [];
  if (!appState.channelGroup || appState.channelGroup === "all") return all;
  return all.filter((c) => c.group === appState.channelGroup);
}

function populateDeviceSelectors() {
  const devs = appState.devices || [];
  knownDeviceOptions.replaceChildren(
    ...devs.map((d) => {
      const o = document.createElement("option");
      o.value = d.device_id;
      return o;
    })
  );

  deviceSelect.replaceChildren();
  if (devs.length === 0) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = appState.settings?.data_source_mode === "REAL" ? "真实接口暂无设备" : "测试工具未连接";
    deviceSelect.appendChild(opt);
    appState.selectedDeviceId = "";
    renderChannelFilterButtons();
    return;
  }

  for (const d of devs) {
    const opt = document.createElement("option");
    opt.value = d.device_id;
    opt.textContent = d.display_name && d.display_name !== d.device_id
      ? `${d.device_id} · ${d.display_name}`
      : d.device_id;
    deviceSelect.appendChild(opt);
  }

  const cur = devs.find((d) => d.device_id === appState.selectedDeviceId);
  const firstWithData = devs.find((d) => Number(d.point_count || 0) > 0);
  if (!cur) {
    appState.selectedDeviceId = (firstWithData || devs[0]).device_id;
  } else if (!appState.userPickedDevice && Number(cur.point_count || 0) === 0 && firstWithData) {
    appState.selectedDeviceId = firstWithData.device_id;
  }
  deviceSelect.value = appState.selectedDeviceId;

  const activeDev = devs.find((d) => d.device_id === appState.selectedDeviceId);
  if (activeDev?.channels?.length) {
    syncChannelSchemas(activeDev.channels);
  }
  renderChannelFilterButtons();
}

function updateDeviceStatusBar() {
  const dev = appState.devices.find((d) => d.device_id === appState.selectedDeviceId);
  if (!dev) {
    deviceDot.className = "status-dot";
    deviceLiveReadout.textContent = "无设备";
    return;
  }
  const fInfo = FRESHNESS_LABELS[dev.freshness] || FRESHNESS_LABELS.NO_DATA;
  const st = dev.latest_state || "NORMAL";
  const dotCls = st === "CRITICAL_CAVITATION" || st === "TRIP_SHUTDOWN" || (dev.latest_alarm && dev.latest_alarm !== "NONE")
    ? "critical"
    : fInfo.dot;
  deviceDot.className = `status-dot ${dotCls}`;
  const maxTxt = dev.max_time ? dev.max_time.replace("T", " ").slice(0, 19) : "—";
  const loc = dev.location ? `${dev.location} · ` : "";
  deviceLiveReadout.textContent = `${loc}最新 ${maxTxt} · ${Number(dev.point_count || 0).toLocaleString()} 帧`;
}

function buildChartsGrid() {
  const visible = getVisibleChannels();
  if (visible.length === 0) {
    const empty = el("div", "empty-panel");
    empty.append(el("strong", "", "无设备"));
    deviceChartsGrid.replaceChildren(empty);
    return;
  }
  deviceChartsGrid.replaceChildren(
    ...visible.map((ch) => {
      const card = el("div", "chart-card");
      card.dataset.channel = ch.key;

      const head = el("div", "chart-card-head");
      head.appendChild(el("span", "chart-card-title", `${ch.label || ch.key} (${ch.unit || ""})`));
      const meta = el("div", "chart-card-meta num");
      const valSpan = el("strong", "", "—");
      valSpan.id = `ch-val-${ch.key}`;
      const rangeSpan = el("span", "muted", "实时");
      rangeSpan.id = `ch-range-${ch.key}`;
      meta.append(valSpan, rangeSpan);
      head.appendChild(meta);

      const wrap = el("div", "chart-canvas-wrap");
      const canvas = document.createElement("canvas");
      canvas.className = "chart-canvas";
      canvas.id = `ch-canvas-${ch.key}`;
      wrap.appendChild(canvas);

      attachChartInteractions(canvas, ch.key);
      card.append(head, wrap);
      return card;
    })
  );
  renderAllChartCanvases();
}

function getDampedYBounds(st, vals, refs) {
  const dataMin = Math.min(...vals);
  const dataMax = Math.max(...vals);
  const minSpan = st.minSpan || 2.0;

  // 若已有阻尼量程且全部数据舒适地落于内部（留出 4% 缓冲且没有严重过度缩小），保持纵轴静止不跳动
  if (st.yBounds) {
    const curSpan = st.yBounds.max - st.yBounds.min;
    const marginGuard = curSpan * 0.04;
    const fitsCleanly = dataMin >= st.yBounds.min + marginGuard && dataMax <= st.yBounds.max - marginGuard;
    const notTooEmpty = (dataMax - dataMin) >= curSpan * 0.12 || curSpan <= minSpan * 1.15;
    if (fitsCleanly && notTooEmpty) {
      return st.yBounds;
    }
  }

  let lo = dataMin;
  let hi = dataMax;
  for (const ref of refs) {
    if (Number.isFinite(ref) && Math.abs(ref - (lo + hi) * 0.5) <= Math.max(minSpan * 2.5, (hi - lo) * 3)) {
      lo = Math.min(lo, ref);
      hi = Math.max(hi, ref);
    }
  }
  const center = (lo + hi) * 0.5;
  const targetSpan = Math.max(minSpan, (hi - lo) * 1.32);
  st.yBounds = { min: center - targetSpan * 0.5, max: center + targetSpan * 0.5 };
  return st.yBounds;
}

function getSampleAtOrBefore(pts, targetMs) {
  if (!pts.length) return null;
  let best = pts[0];
  let bestDiff = Math.abs(pts[0].ms - targetMs);
  for (let i = 1; i < pts.length; i += 1) {
    const diff = Math.abs(pts[i].ms - targetMs);
    if (diff < bestDiff) {
      bestDiff = diff;
      best = pts[i];
    }
    if (pts[i].ms > targetMs && diff > bestDiff) break;
  }
  // 只有距离目标时刻在采样区间合理范围内才算有效读数，落入空白期返回 null
  if (bestDiff > 60_000) return null;
  return best;
}

function renderChartCanvas(key) {
  const st = chartStates.get(key);
  const canvas = document.getElementById(`ch-canvas-${key}`);
  if (!st || !canvas) return;

  const rect = canvas.getBoundingClientRect();
  const width = Math.max(260, Math.floor(rect.width || 480));
  const height = Math.max(150, Math.floor(rect.height || 210));
  const dpr = window.devicePixelRatio || 1;
  if (canvas.width !== width * dpr || canvas.height !== height * dpr) {
    canvas.width = width * dpr;
    canvas.height = height * dpr;
  }

  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  const isDark = themeState.mode === "dark";
  const bg = isDark ? "#181e26" : "#ffffff";
  const gridColor = isDark ? "#2a3441" : "#e5eaf1";
  const textColor = isDark ? "#8894a4" : "#59636e";
  const axisColor = isDark ? "#6ba3d6" : "#255482";
  const spanHighlight = isDark ? "rgba(91, 155, 213, 0.08)" : "rgba(37, 84, 130, 0.06)";
  const pad = { top: 20, right: 16, bottom: 24, left: 48 };
  const plotW = Math.max(40, width - pad.left - pad.right);
  const plotH = Math.max(40, height - pad.top - pad.bottom);

  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, width, height);

  const viewStart = st.viewStartMs;
  const viewEnd = st.viewEndMs;
  const valEl = document.getElementById(`ch-val-${key}`);
  const rangeEl = document.getElementById(`ch-range-${key}`);

  const visiblePts = (st.points || [])
    .map((p) => ({ ms: parseNaiveMs(p.ts), ts: p.ts, v: p[key] }))
    .filter((pt) => Number.isFinite(pt.ms) && Number.isFinite(pt.v) && pt.ms >= viewStart && pt.ms <= viewEnd)
    .sort((a, b) => a.ms - b.ms);

  if (rangeEl) {
    rangeEl.textContent = Number.isFinite(viewStart) && Number.isFinite(viewEnd) && viewEnd > viewStart
      ? `${formatShortTime(viewStart)}~${formatShortTime(viewEnd)}`
      : "—";
  }

  const axisPt = Number.isFinite(st.axisMs) ? getSampleAtOrBefore(visiblePts, st.axisMs) : null;
  if (valEl) {
    const shownV = axisPt ? axisPt.v : (visiblePts.length > 0 ? visiblePts[visiblePts.length - 1].v : null);
    valEl.textContent = shownV !== null ? `${shownV} ${st.unit}` : "—";
  }

  if (!Number.isFinite(viewStart) || !Number.isFinite(viewEnd) || viewEnd <= viewStart) return;
  const xSpan = Math.max(1000, viewEnd - viewStart);
  const toX = (ms) => pad.left + ((ms - viewStart) / xSpan) * plotW;

  // 若选中区间完全无数据：呈现纯空白背景（仅保留起止时间底标与可拖演化轴）
  if (visiblePts.length === 0) {
    ctx.fillStyle = textColor;
    ctx.font = "11px Consolas, monospace";
    ctx.fillText(formatShortTime(viewStart), pad.left, height - 6);
    const endTxt = formatShortTime(viewEnd);
    ctx.fillText(endTxt, width - pad.right - ctx.measureText(endTxt).width, height - 6);
    drawEvolutionAxis(ctx, st, { pad, width, height, plotW, plotH, toX, toY: null, visiblePts, axisPt, axisColor, spanHighlight, bg, isDark });
    return;
  }

  const dz = st.danger_zones || {};
  const warnV = Number.isFinite(dz.warn) ? dz.warn : null;
  const tripV = Number.isFinite(dz.trip) ? dz.trip : null;

  const bounds = getDampedYBounds(st, visiblePts.map((p) => p.v), [warnV, tripV]);
  const yMin = bounds.min;
  const yMax = bounds.max;
  const ySpan = Math.max(0.05, yMax - yMin);
  const toY = (v) => pad.top + ((yMax - v) / ySpan) * plotH;

  // 危险区间淡色提示带（依据协议 danger_zones）
  const dangerFill = isDark ? "rgba(240, 106, 99, 0.08)" : "rgba(196, 49, 43, 0.06)";
  const warnBoundary = Number.isFinite(warnV) ? warnV : tripV;
  if (Number.isFinite(warnBoundary)) {
    if (dz.direction === "high" && warnBoundary < yMax) {
      const topY = pad.top;
      const botY = Math.min(pad.top + plotH, Math.max(pad.top, toY(warnBoundary)));
      if (botY > topY) {
        ctx.fillStyle = dangerFill;
        ctx.fillRect(pad.left, topY, plotW, botY - topY);
      }
    } else if (dz.direction === "low" && warnBoundary > yMin) {
      const topY = Math.max(pad.top, Math.min(pad.top + plotH, toY(warnBoundary)));
      const botY = pad.top + plotH;
      if (botY > topY) {
        ctx.fillStyle = dangerFill;
        ctx.fillRect(pad.left, topY, plotW, botY - topY);
      }
    }
  }

  // 水平网格线 & Y 轴刻度
  ctx.strokeStyle = gridColor;
  ctx.lineWidth = 1;
  ctx.font = "11px Consolas, monospace";
  ctx.fillStyle = textColor;
  for (let i = 0; i <= 3; i += 1) {
    const val = yMin + (ySpan * i) / 3;
    const py = toY(val);
    ctx.beginPath();
    ctx.moveTo(pad.left, py);
    ctx.lineTo(width - pad.right, py);
    ctx.stroke();
    ctx.fillText(val.toFixed(st.dec === 3 ? 2 : 1), 4, py + 4);
  }

  // 阈值线
  for (const [ref, dashColor] of [[warnV, "#d97706"], [tripV, "#c4312b"]]) {
    if (!Number.isFinite(ref) || ref < yMin || ref > yMax) continue;
    const py = toY(ref);
    ctx.save();
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = dashColor;
    ctx.beginPath();
    ctx.moveTo(pad.left, py);
    ctx.lineTo(width - pad.right, py);
    ctx.stroke();
    ctx.restore();
  }

  // 演化轴左侧分析区间底色
  const axisX = Math.max(pad.left, Math.min(width - pad.right, toX(st.axisMs || viewEnd)));
  if (!st.axisPinnedRight && axisX > pad.left) {
    ctx.fillStyle = spanHighlight;
    ctx.fillRect(pad.left, pad.top, axisX - pad.left, plotH);
  }

  // 折线绘制（间隔 > 120s 自动断线）
  ctx.strokeStyle = st.color;
  ctx.lineWidth = 1.8;
  ctx.beginPath();
  let penDown = false;
  let prevMs = 0;
  for (const pt of visiblePts) {
    const px = toX(pt.ms);
    const py = toY(pt.v);
    if (!penDown || pt.ms - prevMs > 120_000) {
      ctx.moveTo(px, py);
      penDown = true;
    } else {
      ctx.lineTo(px, py);
    }
    prevMs = pt.ms;
  }
  ctx.stroke();

  // X 轴时间刻度
  ctx.fillStyle = textColor;
  ctx.fillText(formatShortTime(viewStart), pad.left, height - 6);
  const midTxt = formatShortTime(viewStart + xSpan * 0.5);
  ctx.fillText(midTxt, pad.left + plotW * 0.5 - ctx.measureText(midTxt).width / 2, height - 6);
  const endTxt = formatShortTime(viewEnd);
  ctx.fillText(endTxt, width - pad.right - ctx.measureText(endTxt).width, height - 6);

  drawEvolutionAxis(ctx, st, { pad, width, height, plotW, plotH, toX, toY, visiblePts, axisPt, axisColor, spanHighlight, bg, isDark });
}

function drawEvolutionAxis(ctx, st, env) {
  const { pad, width, plotH, toX, toY, axisPt, axisColor, bg } = env;
  const targetMs = Number.isFinite(st.axisMs) && st.axisMs > 0 ? st.axisMs : st.viewEndMs;
  const axisX = Math.max(pad.left, Math.min(width - pad.right, toX(targetMs)));

  ctx.save();
  // 演化轴竖线
  ctx.strokeStyle = axisColor;
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.moveTo(axisX, pad.top - 4);
  ctx.lineTo(axisX, pad.top + plotH);
  ctx.stroke();

  // 顶部拖动手柄标签
  const label = `演 ${formatShortTime(targetMs)}`;
  ctx.font = "600 10px Consolas, monospace";
  const tw = ctx.measureText(label).width + 10;
  const pillX = Math.max(pad.left, Math.min(width - pad.right - tw, axisX - tw / 2));
  const pillY = 2;
  ctx.fillStyle = axisColor;
  ctx.beginPath();
  ctx.roundRect(pillX, pillY, tw, 14, 4);
  ctx.fill();
  ctx.fillStyle = "#ffffff";
  ctx.fillText(label, pillX + 5, pillY + 10.5);

  // 演化轴曲线交点指示球与数值
  if (axisPt && toY) {
    const py = toY(axisPt.v);
    ctx.fillStyle = st.color;
    ctx.strokeStyle = bg;
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(axisX, py, 4.5, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();
  }
  ctx.restore();
}

function renderAllChartCanvases() {
  for (const ch of getVisibleChannels()) {
    renderChartCanvas(ch.key);
  }
}

/* 客户端协议驱动指标计算引擎：根据接口方声明的 metrics_spec 与 danger_zones 即时计算当前演化轴状态 */
function classifyDangerZone(val, dz) {
  if (!Number.isFinite(val) || !dz) return { label: "正常", severity: "ok" };
  const dir = dz.direction || "high";
  const w = Number.isFinite(dz.warn) ? dz.warn : null;
  const t = Number.isFinite(dz.trip) ? dz.trip : null;
  if (dir === "high") {
    if (t !== null && val >= t) return { label: "危险停机区", severity: "danger" };
    if (w !== null && val >= w) return { label: "预警区", severity: "warn" };
  } else if (dir === "low") {
    if (t !== null && val <= t) return { label: "危险区", severity: "danger" };
    if (w !== null && val <= w) return { label: "预警区", severity: "warn" };
  }
  return { label: "安全区", severity: "ok" };
}

function linearSlopePerMin(pts, key) {
  const valid = pts.filter((p) => Number.isFinite(p.ms) && Number.isFinite(p[key]));
  if (valid.length < 2 || valid[valid.length - 1].ms <= valid[0].ms) return 0;
  // 优先用末段最多 180 帧计算瞬时斜率，灵敏反映当前恶化速度
  const tail = valid.length > 180 ? valid.slice(valid.length - 180) : valid;
  const t0 = tail[0].ms;
  let xSum = 0;
  let ySum = 0;
  for (const p of tail) {
    xSum += (p.ms - t0) / 60_000;
    ySum += p[key];
  }
  const xm = xSum / tail.length;
  const ym = ySum / tail.length;
  let num = 0;
  let den = 0;
  for (const p of tail) {
    const dx = (p.ms - t0) / 60_000 - xm;
    num += dx * (p[key] - ym);
    den += dx * dx;
  }
  return den > 1e-9 ? num / den : 0;
}

function evaluateMetricSpec(spec, ctx) {
  const { st, pts, axisRaw, axisVal, dz, slope, minPt, maxPt, meanV, stdV, cvPct } = ctx;
  const dec = st.dec;
  const f = (v, d = dec) => (Number.isFinite(v) ? Number(v.toFixed(d)) : "—");
  const u = st.unit || "";

  if (!pts.length || !axisRaw) {
    return { label: spec.label, value: "—", severity: "ok" };
  }

  switch (spec.op) {
    case "latest": {
      const z = classifyDangerZone(axisVal, dz);
      return { label: spec.label, value: `${f(axisVal)} ${u}`, severity: z.severity };
    }
    case "danger_margin": {
      const w = Number.isFinite(dz.warn) ? dz.warn : null;
      const t = Number.isFinite(dz.trip) ? dz.trip : null;
      const target = t !== null ? t : w;
      if (target === null) {
        return { label: spec.label, value: `${f(axisVal)} ${u}`, severity: "ok" };
      }
      const z = classifyDangerZone(axisVal, dz);
      const isLow = dz.direction === "low";
      const marginTrip = isLow ? (axisVal - target) : (target - axisVal);
      const marginWarn = w !== null ? (isLow ? (axisVal - w) : (w - axisVal)) : null;
      const nearSev = z.severity !== "ok"
        ? z.severity
        : (marginWarn !== null && marginWarn <= Math.max(0.02, Math.abs(target) * 0.08) ? "warn" : "ok");
      return {
        label: spec.label,
        value: `${marginTrip >= 0 ? "+" : ""}${f(marginTrip)} ${u}`,
        severity: nearSev,
      };
    }
    case "rate_eta": {
      const dir = dz.direction || "high";
      const w = Number.isFinite(dz.warn) ? dz.warn : null;
      const t = Number.isFinite(dz.trip) ? dz.trip : null;
      const rateTxt = `${slope >= 0 ? "+" : ""}${f(slope, 3)} ${u}/min`;
      let etaTxt = "";
      let sev = "ok";
      const dangerThreshold = t !== null ? t : w;
      if (dangerThreshold !== null) {
        let eta = Infinity;
        if (dir === "high" && axisVal < dangerThreshold && slope > 1e-3) {
          eta = (dangerThreshold - axisVal) / slope;
        } else if (dir === "low" && axisVal > dangerThreshold && slope < -1e-4) {
          eta = (axisVal - dangerThreshold) / Math.abs(slope);
        }
        if (Number.isFinite(eta) && eta <= 120) {
          etaTxt = ` · ${eta < 1 ? `${Math.round(eta * 60)}s` : `${eta.toFixed(1)}m`}`;
          if (eta <= 15) sev = "danger";
          else if (eta <= 60) sev = "warn";
        }
      }
      return { label: spec.label, value: `${rateTxt}${etaTxt}`, severity: sev };
    }
    case "diff": {
      const ov = Number(axisRaw[spec.other]);
      if (!Number.isFinite(ov)) return { label: spec.label, value: "—", severity: "ok" };
      const diff = axisVal - ov;
      const unitTxt = spec.unit || u;
      let sev = "ok";
      if (st.key.startsWith("temp_")) {
        if (Math.abs(diff) >= 20) sev = "danger";
        else if (Math.abs(diff) >= 12) sev = "warn";
      }
      if (st.key === "press_out") {
        if (diff < 0.08) sev = "danger";
        else if (diff < 0.15) sev = "warn";
      }
      return { label: spec.label, value: `${diff >= 0 ? "+" : ""}${f(diff)} ${unitTxt}`, severity: sev };
    }
    case "ratio": {
      const nv = Number(axisRaw[spec.num || st.key]);
      const dv = Number(axisRaw[spec.den]);
      if (!Number.isFinite(nv) || !Number.isFinite(dv) || Math.abs(dv) < 1e-6) {
        return { label: spec.label, value: "—", severity: "ok" };
      }
      const r = nv / dv;
      const sev = (spec.num === "vib_de" && r >= 3.0) ? "danger" : (spec.num === "vib_de" && r >= 2.2) ? "warn" : "ok";
      return { label: spec.label, value: `${f(r, 2)} ${spec.unit || ""}`.trim(), severity: sev };
    }
    case "coupled": {
      const ov = Number(axisRaw[spec.other]);
      if (!Number.isFinite(ov)) return { label: spec.label, value: "—", severity: "ok" };
      const na = Math.max(0, (axisVal - Number(spec.a_base || 0)) / Math.max(1e-6, Number(spec.a_span || 1)));
      const nb = Math.max(0, (ov - Number(spec.b_base || 0)) / Math.max(1e-6, Number(spec.b_span || 1)));
      const score = Math.min(100, Math.round((na * 0.5 + nb * 0.5) * 100));
      const sev = score >= 85 ? "danger" : score >= 55 ? "warn" : "ok";
      return { label: spec.label, value: `${score}%`, severity: sev };
    }
    case "cavitation_risk": {
      const vib = Number(axisRaw[spec.vib_key || "vib_de"]);
      const flow = Number(axisRaw[spec.flow_key || "flow"]);
      let pct = 12;
      if (Number.isFinite(dz.warn) && axisVal <= dz.warn) pct += 35;
      if (Number.isFinite(dz.trip) && axisVal <= dz.trip) pct += 40;
      else if (axisVal < 0.01) pct += Math.min(30, Math.round((0.01 - axisVal) * 500));
      if (Number.isFinite(vib) && vib >= 2.8) pct += Math.min(30, Math.round((vib - 2.8) * 12));
      if (Number.isFinite(flow) && flow < 85) pct += Math.min(25, Math.round(85 - flow));
      pct = Math.max(0, Math.min(100, pct));
      const sev = pct >= 75 ? "danger" : pct >= 45 ? "warn" : "ok";
      return { label: spec.label, value: `${pct}%`, severity: sev };
    }
    case "breach_peak": {
      let bw = 0;
      let bt = 0;
      const isLow = dz.direction === "low";
      for (const p of pts) {
        if (!isLow) {
          if (Number.isFinite(dz.warn) && p.v >= dz.warn) bw += 1;
          if (Number.isFinite(dz.trip) && p.v >= dz.trip) bt += 1;
        } else {
          if (Number.isFinite(dz.warn) && p.v <= dz.warn) bw += 1;
          if (Number.isFinite(dz.trip) && p.v <= dz.trip) bt += 1;
        }
      }
      const extremum = isLow ? minPt : maxPt;
      const sev = bt > 0 ? "danger" : bw > 0 ? "warn" : "ok";
      const valTxt = (bt > 0 || bw > 0) ? `${f(extremum.v)} ${u} · ${bt || bw}帧` : `${f(extremum.v)} ${u}`;
      return { label: spec.label, value: valTxt, severity: sev };
    }
    case "extrema_band":
      return { label: spec.label, value: `${f(minPt.v)} ~ ${f(maxPt.v)} ${u}`, severity: "ok" };
    case "crest_factor": {
      const absMean = Math.max(1e-6, Math.abs(meanV));
      const cf = Math.max(Math.abs(maxPt.v), Math.abs(minPt.v)) / absMean;
      const sev = cf >= 2.1 ? "danger" : cf >= 1.65 ? "warn" : "ok";
      return { label: spec.label, value: `${cf.toFixed(2)} ×`, severity: sev };
    }
    case "volatility": {
      const sev = cvPct >= 15 ? "danger" : cvPct >= 7 ? "warn" : "ok";
      return { label: spec.label, value: `${cvPct}%`, severity: sev };
    }
    case "hydraulic_power": {
      const q = st.key === "flow" ? axisVal : Number(axisRaw[spec.flow_key || "flow"]);
      const pout = st.key === "press_out" ? axisVal : Number(axisRaw[spec.pout_key || "press_out"]);
      const pin = st.key === "press_in" ? axisVal : Number(axisRaw[spec.pin_key || "press_in"]);
      if (!Number.isFinite(q) || !Number.isFinite(pout) || !Number.isFinite(pin)) {
        return { label: spec.label, value: "—", severity: "ok" };
      }
      const kw = (Math.max(0, pout - pin) * q) / 3.6;
      return { label: spec.label, value: `${kw.toFixed(2)} kW`, severity: "ok" };
    }
    case "dp_flow_ratio": {
      const pout = Number(axisRaw[spec.pout_key || "press_out"]);
      const pin = Number(axisRaw[spec.pin_key || "press_in"]);
      if (!Number.isFinite(pout) || !Number.isFinite(pin) || axisVal < 1) {
        return { label: spec.label, value: "—", severity: "ok" };
      }
      const resRatio = (Math.max(0, pout - pin) * 1000) / axisVal;
      const sev = resRatio > 7.5 ? "danger" : resRatio > 5.5 ? "warn" : "ok";
      return { label: spec.label, value: `${resRatio.toFixed(2)} kPa/(m³/h)`, severity: sev };
    }
    case "efficiency_proxy": {
      const q = Number(axisRaw[spec.flow_key || "flow"]);
      const pout = Number(axisRaw[spec.pout_key || "press_out"]);
      const pin = Number(axisRaw[spec.pin_key || "press_in"]);
      if (!Number.isFinite(q) || !Number.isFinite(pout) || !Number.isFinite(pin) || axisVal < 1) {
        return { label: spec.label, value: "—", severity: "ok" };
      }
      const hydKw = Math.max(0, pout - pin) * q / 3.6;
      const elecKw = 1.732 * 0.38 * axisVal * 0.85;
      const eff = Math.min(99, (hydKw / Math.max(0.1, elecKw)) * 100);
      const sev = eff < 30 ? "danger" : eff < 45 ? "warn" : "ok";
      return { label: spec.label, value: `${eff.toFixed(1)}%`, severity: sev };
    }
    default:
      return { label: spec.label || spec.id, value: `${f(axisVal)} ${u}`, severity: "ok" };
  }
}

function computeLocalChannelMetrics(st) {
  const endMs = Number.isFinite(st.axisMs) && st.axisMs > 0 ? st.axisMs : st.viewEndMs;
  const startMs = st.viewStartMs;
  const rawPts = (st.points || [])
    .map((p) => ({ ...p, ms: parseNaiveMs(p.ts), v: Number(p[st.key]) }))
    .filter((pt) => Number.isFinite(pt.ms) && Number.isFinite(pt.v) && pt.ms >= startMs && pt.ms <= endMs)
    .sort((a, b) => a.ms - b.ms);

  const dz = st.danger_zones || { direction: "high", warn: null, trip: null, range_text: "" };
  const axisRaw = getSampleAtOrBefore(rawPts, endMs);
  const axisVal = axisRaw ? axisRaw.v : null;

  let minPt = rawPts[0] || { v: NaN, ts: "" };
  let maxPt = rawPts[0] || { v: NaN, ts: "" };
  let sum = 0;
  for (const p of rawPts) {
    sum += p.v;
    if (p.v < minPt.v) minPt = p;
    if (p.v > maxPt.v) maxPt = p;
  }
  const meanV = rawPts.length ? sum / rawPts.length : NaN;
  let sq = 0;
  for (const p of rawPts) sq += (p.v - meanV) ** 2;
  const stdV = rawPts.length > 1 ? Math.sqrt(sq / rawPts.length) : 0;
  const cvPct = Math.abs(meanV) > 1e-9 ? Number(((stdV / Math.abs(meanV)) * 100).toFixed(2)) : 0;
  const slope = linearSlopePerMin(rawPts, "v");

  const specs = Array.isArray(st.metrics_spec) && st.metrics_spec.length > 0
    ? st.metrics_spec
    : [{ id: "axis_val", label: "当前值", op: "latest" }, { id: "extrema", label: "峰谷范围", op: "extrema_band" }];

  const ctx = { st, pts: rawPts, rawPts, axisRaw, axisVal, dz, slope, minPt, maxPt, meanV, stdV, cvPct };
  const cards = specs.map((spec) => evaluateMetricSpec(spec, ctx));

  return {
    device_id: appState.selectedDeviceId,
    label: st.title,
    start_iso: formatMsLocal(startMs),
    axis_iso: formatMsLocal(endMs),
    cards,
  };
}

function renderLiveChannelMetrics(key) {
  const st = chartStates.get(key);
  if (!st) return;
  const m = computeLocalChannelMetrics(st);
  cmTitle.textContent = m.label;
  cmRangeLabel.textContent = `${m.start_iso.slice(11, 19)} ~ ${m.axis_iso.slice(11, 19)}`;

  cmGrid.replaceChildren(
    ...m.cards.map((item) => {
      const cls = item.severity === "danger" ? "cm-cell is-danger" : item.severity === "warn" ? "cm-cell is-warn" : "cm-cell";
      const c = el("div", cls);
      c.append(el("span", "", item.label), el("strong", "num", item.value));
      return c;
    })
  );
}

function openChannelMetrics(key) {
  appState.activeMetricsKey = key;
  renderLiveChannelMetrics(key);
  if (!cmDialog.open) {
    cmDialog.show(); // 非模态浮窗，允许同时在画布上拖动演化轴并实时重算指标
  }
}

closeCmBtn.addEventListener("click", () => {
  appState.activeMetricsKey = "";
  cmDialog.close();
});

function mergeSeriesPoints(existing, incoming, keepStartMs, keepEndMs) {
  const byTs = new Map();
  for (const p of (existing || [])) byTs.set(p.ts, p);
  for (const p of (incoming || [])) byTs.set(p.ts, p);
  let merged = Array.from(byTs.values())
    .filter((p) => {
      const ms = parseNaiveMs(p.ts);
      if (!Number.isFinite(ms)) return false;
      if (Number.isFinite(keepStartMs) && ms < keepStartMs) return false;
      if (Number.isFinite(keepEndMs) && ms > keepEndMs) return false;
      return true;
    })
    .sort((a, b) => parseNaiveMs(a.ts) - parseNaiveMs(b.ts));
  if (merged.length > 4000) {
    merged = merged.slice(merged.length - 4000);
  }
  return merged;
}

async function fetchExactChartWindow(key, mergeOnly = false) {
  const st = chartStates.get(key);
  if (!st || !appState.selectedDeviceId || !Number.isFinite(st.viewStartMs) || !Number.isFinite(st.viewEndMs)) return;
  const reqStartMs = mergeOnly ? st.viewStartMs - 60_000 : st.viewStartMs;
  const reqEndMs = mergeOnly ? st.viewEndMs + 120_000 : st.viewEndMs;
  const qs = new URLSearchParams({
    device_id: appState.selectedDeviceId,
    mode: "inspect",
    exact_window: "true",
    start_time: formatMsLocal(reqStartMs),
    end_time: formatMsLocal(reqEndMs),
  });
  st.prefetching = true;
  try {
    const res = await consoleFetch(`/api/scada/series?${qs.toString()}`);
    if (!res.ok) return;
    const data = await res.json();
    const fetched = data.series || [];
    const bMinMs = parseNaiveMs(data.device_bounds?.min_time);
    const bMaxMs = parseNaiveMs(data.device_bounds?.max_time);
    if (Number.isFinite(bMinMs) && bMinMs > 0) {
      st.earliestMs = st.earliestMs > 0 ? Math.min(st.earliestMs, bMinMs) : bMinMs;
    } else if (fetched.length > 0) {
      const fMs = parseNaiveMs(fetched[0].ts);
      if (Number.isFinite(fMs)) st.earliestMs = st.earliestMs > 0 ? Math.min(st.earliestMs, fMs) : fMs;
    }
    if (Number.isFinite(bMaxMs) && bMaxMs > 0) {
      st.latestMs = Math.max(st.latestMs || 0, bMaxMs);
    }
    if (mergeOnly) {
      const keepLo = Math.min(st.viewStartMs, (st.latestMs || st.viewEndMs) - st.spanMs) - 60_000;
      const keepHi = Math.max(st.viewEndMs, st.latestMs || st.viewEndMs) + 120_000;
      st.points = mergeSeriesPoints(st.points, fetched, keepLo, keepHi);
    } else if (fetched.length > 0 || st.points.length === 0) {
      st.points = fetched;
    }
    clampAxisToDataBounds(st);
    st.thresholds = data.thresholds || appState.latestThresholds;
    st.yBounds = null;
    renderChartCanvas(key);
    if (cmDialog.open && appState.activeMetricsKey === key) {
      renderLiveChannelMetrics(key);
    }
  } catch { /* ignore */ } finally {
    st.prefetching = false;
  }
}

function scheduleExactFetch(key, delayMs = 130, mergeOnly = false) {
  const st = chartStates.get(key);
  if (!st) return;
  clearTimeout(st.fetchTimer);
  st.fetchTimer = setTimeout(() => fetchExactChartWindow(key, mergeOnly), delayMs);
}

async function initDeviceHistoryAndStream() {
  closeDeviceStream();
  try {
    const devRes = await consoleFetch("/api/console/devices");
    if (devRes.ok) appState.devices = await devRes.json();
  } catch { /* ignore */ }

  populateDeviceSelectors();
  updateDeviceStatusBar();
  if (!appState.selectedDeviceId) {
    for (const ch of getVisibleChannels()) {
      const st = chartStates.get(ch.key);
      if (!st) continue;
      st.points = [];
      st.viewEndMs = Date.now();
      st.viewStartMs = st.viewEndMs - st.spanMs;
      st.axisPinnedRight = true;
      st.axisRatio = 1.0;
      st.axisMs = st.viewEndMs;
      renderChartCanvas(ch.key);
    }
    return;
  }

  // 1. 首次全量拉取可配默认跨度历史（之后由 SSE 每秒增量推 1 帧）
  const defMinutes = getDefaultWindowMinutes();
  const qs = new URLSearchParams({
    device_id: appState.selectedDeviceId,
    mode: "live",
    lookback_minutes: String(defMinutes),
  });
  let lastTs = "";
  try {
    const res = await consoleFetch(`/api/scada/series?${qs.toString()}`);
    if (res.ok) {
      const data = await res.json();
      if (Array.isArray(data.channels) && data.channels.length > 0) {
        syncChannelSchemas(data.channels);
      }
      const boundsMinMs = parseNaiveMs(data.device_bounds?.min_time);
      const boundsMaxMs = parseNaiveMs(data.device_bounds?.max_time || data.end_time);
      const pts = data.series || [];
      const firstPtMs = pts.length > 0 ? parseNaiveMs(pts[0].ts) : NaN;
      const lastPtMs = pts.length > 0 ? parseNaiveMs(pts[pts.length - 1].ts) : NaN;
      const endMs = Number.isFinite(boundsMaxMs) ? boundsMaxMs : (Number.isFinite(lastPtMs) ? lastPtMs : Date.now());
      const minMs = Number.isFinite(boundsMinMs) ? boundsMinMs : (Number.isFinite(firstPtMs) ? firstPtMs : (endMs - defMinutes * 60_000));
      lastTs = pts.length > 0 ? pts[pts.length - 1].ts : (data.device_bounds?.max_time || "");
      appState.latestThresholds = data.thresholds || {};

      for (const ch of appState.channelSchemas) {
        const st = chartStates.get(ch.key);
        if (!st) continue;
        st.thresholds = appState.latestThresholds;
        st.earliestMs = Number.isFinite(minMs) ? (st.earliestMs > 0 ? Math.min(st.earliestMs, minMs) : minMs) : st.earliestMs;
        st.latestMs = Math.max(st.latestMs || 0, endMs);
        if (st.followLive) {
          st.viewEndMs = st.axisPinnedRight ? endMs : (endMs - (st.liveLagMs || 0));
          st.viewStartMs = st.viewEndMs - st.spanMs;
          st.points = pts.filter((p) => {
            const ms = parseNaiveMs(p.ts);
            return Number.isFinite(ms) && ms >= st.viewStartMs - 60_000 && ms <= st.latestMs + 10_000;
          });
          if (st.axisPinnedRight) {
            st.axisMs = st.viewEndMs;
            st.axisRatio = 1.0;
            st.liveLagMs = 0;
          } else {
            st.axisMs = Math.max(st.viewStartMs, Math.min(st.viewEndMs, st.axisMs || (st.viewStartMs + st.axisRatio * st.spanMs)));
            st.axisRatio = Math.max(0.02, Math.min(0.98, (st.axisMs - st.viewStartMs) / Math.max(1000, st.spanMs)));
          }
          clampAxisToDataBounds(st);
          st.yBounds = null;
        }
      }
      renderAllChartCanvases();
      if (cmDialog.open && appState.activeMetricsKey) {
        renderLiveChannelMetrics(appState.activeMetricsKey);
      }
    }
  } catch { /* ignore */ }

  // 2. 开启 SSE 长连接，每秒只推增量最新 1 帧，实现「进一个点、退一个点」滑窗演进
  const devId = appState.selectedDeviceId;
  streamDeviceId = devId;
  const sseQs = new URLSearchParams({ device_id: devId, after_ts: lastTs });
  const es = new EventSource(`/api/console/scada/stream?${sseQs.toString()}`);
  activeEventSource = es;

  es.addEventListener("frame", (ev) => {
    if (appState.activeView !== "devices" || appState.selectedDeviceId !== devId) return;
    const msg = JSON.parse(ev.data);
    const pt = msg.point;
    if (!pt) return;
    const ptMs = parseNaiveMs(pt.ts);
    if (!Number.isFinite(ptMs)) return;

    if (msg.device_meta) {
      const idx = appState.devices.findIndex((d) => d.device_id === devId);
      if (idx >= 0) appState.devices[idx] = msg.device_meta;
      else appState.devices.push(msg.device_meta);
      updateDeviceStatusBar();
    }

    for (const ch of appState.channelSchemas) {
      const st = chartStates.get(ch.key);
      if (!st) continue;
      if (!st.earliestMs) st.earliestMs = ptMs;
      st.latestMs = Math.max(st.latestMs || 0, ptMs);
      const lastPtMs = st.points.length > 0 ? parseNaiveMs(st.points[st.points.length - 1].ts) : 0;
      if (ptMs > lastPtMs) {
        st.points.push(pt);
      }

      if (st.followLive) {
        const nextEndMs = st.axisPinnedRight ? ptMs : (ptMs - (st.liveLagMs || 0));
        const dt = nextEndMs - st.viewEndMs;
        st.viewEndMs = nextEndMs;
        st.viewStartMs = nextEndMs - st.spanMs;
        const keepLo = Math.min(st.viewStartMs, st.latestMs - st.spanMs) - 60_000;
        while (st.points.length > 0 && parseNaiveMs(st.points[0].ts) < keepLo) {
          st.points.shift();
        }
        if (st.axisPinnedRight) {
          st.axisMs = st.viewEndMs;
          st.axisRatio = 1.0;
          st.liveLagMs = 0;
        } else {
          // 中间位置缩放后持续以 1s/帧随时间轴向前演进，保持屏幕比例与演化轴相对锚点稳定
          const prevAxis = Number.isFinite(st.axisMs) && st.axisMs > 0 ? st.axisMs : (st.viewStartMs + st.axisRatio * st.spanMs);
          st.axisMs = Math.max(st.viewStartMs, Math.min(st.viewEndMs, prevAxis + (Number.isFinite(dt) ? dt : 0)));
          clampAxisToDataBounds(st);
          const lastBufMs = st.points.length > 0 ? parseNaiveMs(st.points[st.points.length - 1].ts) : 0;
          if (!st.prefetching && st.liveLagMs > 0 && st.viewEndMs > lastBufMs - 20_000 && st.viewEndMs < st.latestMs - 2000) {
            scheduleExactFetch(ch.key, 80, true);
          }
        }
        renderChartCanvas(ch.key);
      } else if (ptMs >= st.viewStartMs && ptMs <= st.viewEndMs) {
        clampAxisToDataBounds(st);
        renderChartCanvas(ch.key);
      }
    }

    if (cmDialog.open && appState.activeMetricsKey) {
      renderLiveChannelMetrics(appState.activeMetricsKey);
    }
  });

  es.addEventListener("reset", () => {
    initDeviceHistoryAndStream();
  });
}

/* 鼠标交互：滚轮缩放 + 左键拖移/单击 + 演化轴拖动（严格限制在数据范围内）+ 右键同步 */
let contextTargetKey = "";
function hideContextMenu() {
  chartContextMenu.hidden = true;
  contextTargetKey = "";
}

function getChartDataBounds(st) {
  let lo = Number.isFinite(st.earliestMs) && st.earliestMs > 0 ? st.earliestMs : Infinity;
  let hi = Number.isFinite(st.latestMs) && st.latestMs > 0 ? st.latestMs : -Infinity;
  const pts = st.points || [];
  if (pts.length > 0) {
    const p0 = parseNaiveMs(pts[0].ts);
    const pN = parseNaiveMs(pts[pts.length - 1].ts);
    if (Number.isFinite(p0)) lo = Math.min(lo, p0);
    if (Number.isFinite(pN)) hi = Math.max(hi, pN);
  }
  if (!Number.isFinite(lo) && Number.isFinite(hi)) lo = hi - (st.spanMs || getDefaultSpanMs());
  if (!Number.isFinite(hi) && Number.isFinite(lo)) hi = lo;
  if (!Number.isFinite(lo) || !Number.isFinite(hi)) {
    return { lo: st.viewStartMs, hi: st.viewEndMs };
  }
  if (lo > hi) lo = hi;
  return { lo, hi };
}

function clampAxisToDataBounds(st) {
  if (!st || !Number.isFinite(st.viewStartMs) || !Number.isFinite(st.viewEndMs) || st.viewEndMs <= st.viewStartMs) {
    return;
  }
  const { lo, hi } = getChartDataBounds(st);
  const span = Math.max(10_000, st.viewEndMs - st.viewStartMs);
  if (st.viewEndMs < lo) {
    st.viewStartMs = lo;
    st.viewEndMs = lo + span;
  } else if (st.viewStartMs > hi) {
    st.viewEndMs = hi;
    st.viewStartMs = hi - span;
  }
  const visLo = Math.max(st.viewStartMs, lo);
  const visHi = Math.min(st.viewEndMs, hi);
  const minMs = visLo <= visHi ? visLo : lo;
  const maxMs = visLo <= visHi ? visHi : hi;
  const curAxis = Number.isFinite(st.axisMs) && st.axisMs > 0 ? st.axisMs : maxMs;
  st.axisMs = Math.max(minMs, Math.min(maxMs, curAxis));
  st.axisRatio = Math.max(0.0, Math.min(1.0, (st.axisMs - st.viewStartMs) / Math.max(1000, st.viewEndMs - st.viewStartMs)));
  st.axisPinnedRight = st.axisMs >= hi - 1500 && st.viewEndMs >= hi - 1500;
}

function isNearAxis(st, offsetX, rectWidth) {
  if (!Number.isFinite(st.viewStartMs) || !Number.isFinite(st.viewEndMs) || st.viewEndMs <= st.viewStartMs) return false;
  const padLeft = 48;
  const padRight = 16;
  const plotW = Math.max(40, rectWidth - padLeft - padRight);
  const targetMs = Number.isFinite(st.axisMs) && st.axisMs > 0 ? st.axisMs : st.viewEndMs;
  const axisX = padLeft + Math.max(0, Math.min(1, (targetMs - st.viewStartMs) / (st.viewEndMs - st.viewStartMs))) * plotW;
  return Math.abs(offsetX - axisX) <= 10;
}

function attachChartInteractions(canvas, key) {
  let dragInfo = null;

  canvas.addEventListener("wheel", (ev) => {
    ev.preventDefault();
    const st = chartStates.get(key);
    if (!st || !Number.isFinite(st.viewStartMs) || !Number.isFinite(st.viewEndMs) || st.viewEndMs <= st.viewStartMs) return;
    const curSpan = st.viewEndMs - st.viewStartMs;
    const factor = ev.deltaY < 0 ? 0.78 : 1.28;
    const nextSpan = Math.max(10_000, Math.min(30 * 86_400_000, Math.round(curSpan * factor)));
    const { lo, hi } = getChartDataBounds(st);

    const rawAnchor = st.axisPinnedRight
      ? (st.latestMs || st.viewEndMs)
      : (Number.isFinite(st.axisMs) && st.axisMs > 0 ? st.axisMs : (st.viewStartMs + curSpan * 0.5));
    const anchorMs = Math.max(lo, Math.min(hi, rawAnchor));
    const ratio = Math.max(0.0, Math.min(1.0, (anchorMs - st.viewStartMs) / Math.max(1000, curSpan)));

    st.spanMs = nextSpan;
    st.viewStartMs = anchorMs - ratio * nextSpan;
    st.viewEndMs = st.viewStartMs + nextSpan;
    st.axisMs = anchorMs;
    clampAxisToDataBounds(st);
    if (st.followLive && st.latestMs > 0) {
      st.liveLagMs = st.axisPinnedRight ? 0 : (st.latestMs - st.viewEndMs);
    }

    renderChartCanvas(key);
    if (cmDialog.open && appState.activeMetricsKey === key) renderLiveChannelMetrics(key);
    scheduleExactFetch(key, 120, true);
  }, { passive: false });

  canvas.addEventListener("pointerdown", (ev) => {
    hideContextMenu();
    if (ev.button !== 0) return;
    const st = chartStates.get(key);
    if (!st || !Number.isFinite(st.viewStartMs) || !Number.isFinite(st.viewEndMs)) return;
    const rect = canvas.getBoundingClientRect();
    const offsetX = ev.clientX - rect.left;
    const nearAxis = isNearAxis(st, offsetX, rect.width);

    canvas.setPointerCapture(ev.pointerId);
    dragInfo = {
      pointerId: ev.pointerId,
      mode: nearAxis ? "axis" : "pan",
      startX: ev.clientX,
      origStartMs: st.viewStartMs,
      origEndMs: st.viewEndMs,
      origAxisMs: st.axisMs,
      movedPx: 0,
    };
  });

  canvas.addEventListener("pointermove", (ev) => {
    const st = chartStates.get(key);
    const rect = canvas.getBoundingClientRect();
    if (!dragInfo || ev.pointerId !== dragInfo.pointerId) {
      if (st) {
        canvas.style.cursor = isNearAxis(st, ev.clientX - rect.left, rect.width) ? "ew-resize" : "grab";
      }
      return;
    }

    const dx = ev.clientX - dragInfo.startX;
    dragInfo.movedPx = Math.max(dragInfo.movedPx, Math.abs(dx));

    if (dragInfo.mode === "axis") {
      canvas.style.cursor = "ew-resize";
      const padLeft = 48;
      const padRight = 16;
      const plotW = Math.max(40, rect.width - padLeft - padRight);
      const frac = Math.max(0.0, Math.min(1.0, (ev.clientX - rect.left - padLeft) / plotW));
      const { lo, hi } = getChartDataBounds(st);
      const rawMs = st.viewStartMs + frac * (st.viewEndMs - st.viewStartMs);
      const visLo = Math.max(st.viewStartMs, lo);
      const visHi = Math.min(st.viewEndMs, hi);
      st.axisMs = visLo <= visHi ? Math.max(visLo, Math.min(visHi, rawMs)) : Math.max(lo, Math.min(hi, rawMs));
      clampAxisToDataBounds(st);
      if (st.axisPinnedRight && st.followLive && st.latestMs > 0) {
        st.liveLagMs = 0;
        st.viewEndMs = st.latestMs;
        st.viewStartMs = st.viewEndMs - st.spanMs;
        st.axisMs = st.viewEndMs;
        clampAxisToDataBounds(st);
      } else if (st.followLive && st.latestMs > 0) {
        st.liveLagMs = st.latestMs - st.viewEndMs;
      }
      renderChartCanvas(key);
      if (cmDialog.open && appState.activeMetricsKey === key) {
        renderLiveChannelMetrics(key);
      }
      return;
    }

    if (dragInfo.movedPx <= 3) return;
    const plotW = Math.max(40, rect.width - 64);
    const span = dragInfo.origEndMs - dragInfo.origStartMs;
    const deltaMs = -(dx / plotW) * span;
    const { lo, hi } = getChartDataBounds(st);
    let nextStart = dragInfo.origStartMs + deltaMs;
    let nextEnd = dragInfo.origEndMs + deltaMs;
    const minOverlap = Math.min(span * 0.25, 5000);
    if (nextEnd < lo + minOverlap) {
      nextEnd = lo + minOverlap;
      nextStart = nextEnd - span;
    }
    if (nextStart > hi - minOverlap) {
      nextStart = hi - minOverlap;
      nextEnd = nextStart + span;
    }
    st.viewStartMs = nextStart;
    st.viewEndMs = nextEnd;
    if (Number.isFinite(hi) && hi > 0 && nextEnd >= hi - 2000 && nextStart <= hi) {
      st.followLive = true;
      st.liveLagMs = hi - nextEnd;
    } else {
      st.followLive = false;
      st.liveLagMs = 0;
    }
    st.axisMs = dragInfo.origAxisMs || st.axisMs || st.viewEndMs;
    clampAxisToDataBounds(st);
    renderChartCanvas(key);
    if (cmDialog.open && appState.activeMetricsKey === key) {
      renderLiveChannelMetrics(key);
    }
  });

  canvas.addEventListener("pointerup", (ev) => {
    if (!dragInfo || ev.pointerId !== dragInfo.pointerId) return;
    const d = dragInfo;
    dragInfo = null;
    if (d.movedPx <= 4 && d.mode !== "axis") {
      openChannelMetrics(key);
    } else if (d.mode === "axis" && d.movedPx <= 3) {
      openChannelMetrics(key);
    } else if (d.mode === "pan") {
      fetchExactChartWindow(key);
    }
  });

  canvas.addEventListener("pointercancel", () => { dragInfo = null; });

  canvas.addEventListener("contextmenu", (ev) => {
    ev.preventDefault();
    contextTargetKey = key;
    const x = Math.min(ev.clientX, window.innerWidth - 240);
    const y = Math.min(ev.clientY, window.innerHeight - 190);
    chartContextMenu.style.left = `${x}px`;
    chartContextMenu.style.top = `${y}px`;
    chartContextMenu.hidden = false;
  });
}

chartContextMenu.addEventListener("click", async (ev) => {
  const btn = ev.target.closest("button[data-cact]");
  if (!btn) return;
  const action = btn.dataset.cact;
  const targetKey = contextTargetKey;
  hideContextMenu();
  const src = chartStates.get(targetKey);

  if (action === "sync-all" && src) {
    clampAxisToDataBounds(src);
    const { lo, hi } = getChartDataBounds(src);
    const startMs = src.viewStartMs;
    const endMs = src.viewEndMs;
    const spanMs = src.spanMs;
    const touchesLive = Number.isFinite(hi) && hi > 0 && endMs >= hi - 2000 && startMs <= hi;
    const follow = touchesLive ? true : src.followLive;
    const liveLagMs = follow && Number.isFinite(hi) && hi > 0
      ? (src.axisPinnedRight ? 0 : (hi - endMs))
      : (src.liveLagMs || 0);
    const axisPinned = src.axisPinnedRight;
    const axisRatio = src.axisRatio;
    const axisMs = src.axisMs;

    for (const ch of appState.channelSchemas) {
      const st = chartStates.get(ch.key);
      if (!st) continue;
      if (src.earliestMs > 0 && !st.earliestMs) st.earliestMs = src.earliestMs;
      if (src.latestMs > 0) st.latestMs = Math.max(st.latestMs || 0, src.latestMs);
      st.followLive = follow;
      st.liveLagMs = liveLagMs;
      st.spanMs = spanMs;
      st.viewStartMs = startMs;
      st.viewEndMs = endMs;
      st.axisPinnedRight = axisPinned;
      st.axisRatio = axisRatio;
      st.axisMs = axisMs;
      st.yBounds = null;
      if (src.points.length > 0 && st.points.length === 0) st.points = src.points.slice();
      clampAxisToDataBounds(st);
      renderChartCanvas(ch.key);
    }
    if (!follow && appState.selectedDeviceId && Number.isFinite(startMs) && Number.isFinite(endMs)) {
      const fetchStart = Math.max(lo, startMs);
      const fetchEnd = Math.min(hi, endMs);
      if (fetchEnd > fetchStart) {
        const qs = new URLSearchParams({
          device_id: appState.selectedDeviceId,
          mode: "inspect",
          exact_window: "true",
          start_time: formatMsLocal(fetchStart),
          end_time: formatMsLocal(fetchEnd),
        });
        const res = await consoleFetch(`/api/scada/series?${qs.toString()}`);
        if (res.ok) {
          const data = await res.json();
          const fetched = data.series || [];
          for (const ch of appState.channelSchemas) {
            const st = chartStates.get(ch.key);
            if (!st) continue;
            st.points = mergeSeriesPoints(st.points, fetched, fetchStart - 60_000, Math.max(fetchEnd, st.latestMs || fetchEnd) + 60_000);
            st.yBounds = null;
            clampAxisToDataBounds(st);
            renderChartCanvas(ch.key);
          }
        }
      }
    }
    if (cmDialog.open && appState.activeMetricsKey) {
      renderLiveChannelMetrics(appState.activeMetricsKey);
    }
  } else if (action === "metrics" && targetKey) {
    openChannelMetrics(targetKey);
  } else if (action === "reset-axis" && src) {
    src.axisPinnedRight = true;
    src.axisRatio = 1.0;
    src.liveLagMs = 0;
    if (src.latestMs) {
      src.followLive = true;
      src.viewEndMs = src.latestMs;
      src.viewStartMs = src.latestMs - src.spanMs;
    }
    src.axisMs = src.viewEndMs;
    renderChartCanvas(targetKey);
    if (cmDialog.open && appState.activeMetricsKey === targetKey) renderLiveChannelMetrics(targetKey);
  } else if (action === "live-one" && src) {
    src.followLive = true;
    src.liveLagMs = 0;
    src.axisPinnedRight = true;
    src.axisRatio = 1.0;
    src.yBounds = null;
    initDeviceHistoryAndStream();
  } else if (action === "live-all") {
    resetAllChartsToLive();
  }
});

function resetAllChartsToLive() {
  const defSpan = getDefaultSpanMs();
  for (const ch of appState.channelSchemas) {
    const st = chartStates.get(ch.key);
    if (!st) continue;
    st.followLive = true;
    st.liveLagMs = 0;
    st.spanMs = defSpan;
    st.axisPinnedRight = true;
    st.axisRatio = 1.0;
    st.yBounds = null;
  }
  initDeviceHistoryAndStream();
}

document.addEventListener("click", (ev) => {
  if (!chartContextMenu.hidden && !chartContextMenu.contains(ev.target)) {
    hideContextMenu();
  }
});

deviceSelect.addEventListener("change", () => {
  appState.userPickedDevice = true;
  appState.selectedDeviceId = deviceSelect.value;
  resetAllChartsToLive();
});

channelFilterGroup.addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-chgroup]");
  if (!b) return;
  appState.channelGroup = b.dataset.chgroup;
  for (const btn of channelFilterGroup.querySelectorAll("button[data-chgroup]")) {
    btn.setAttribute("aria-pressed", String(btn === b));
  }
  buildChartsGrid();
});

chartsResetLiveBtn.addEventListener("click", () => resetAllChartsToLive());

/* ==================== 界面 3：设置（真实接口配置 vs 无头测试工具） ==================== */
function showDatasourceMsg(text) {
  datasourceMsg.textContent = text;
  datasourceMsg.hidden = !text;
}

function renderDatasourceSettings() {
  const ds = appState.settings || {};
  const isSim = ds.data_source_mode === "SIMULATOR";
  for (const b of datasourceModeSwitch.querySelectorAll("button[data-dsmode]")) {
    b.setAttribute("aria-pressed", String(b.dataset.dsmode === (isSim ? "SIMULATOR" : "REAL")));
  }

  realInterfacePanel.hidden = isSim;
  simConnectBox.hidden = !isSim;

  const defMin = getDefaultWindowMinutes();
  if (defaultWindowMinutes && document.activeElement !== defaultWindowMinutes) {
    defaultWindowMinutes.value = String(defMin);
  }
  if (defaultWindowPresets) {
    for (const btn of defaultWindowPresets.querySelectorAll("button[data-winmin]")) {
      btn.setAttribute("aria-pressed", String(Number(btn.dataset.winmin) === defMin));
    }
  }

  if (document.activeElement !== simPortStart && ds.sim_port_start) simPortStart.value = String(ds.sim_port_start);
  if (document.activeElement !== simPortEnd && ds.sim_port_end) simPortEnd.value = String(ds.sim_port_end);

  const ri = ds.real_interface || {};
  if (document.activeElement !== realDbUrl && ri.db_url !== undefined) realDbUrl.value = ri.db_url;
  if (document.activeElement !== realDbTable && ri.db_table) realDbTable.value = ri.db_table;
  if (document.activeElement !== realDbInterval && ri.db_interval_sec) realDbInterval.value = String(ri.db_interval_sec);
  if (document.activeElement !== realHttpUrl && ri.http_url !== undefined) realHttpUrl.value = ri.http_url;
  if (document.activeElement !== realHttpHeader && ri.http_auth_header) realHttpHeader.value = ri.http_auth_header;
  if (document.activeElement !== realHttpToken && ri.http_auth_token !== undefined) realHttpToken.value = ri.http_auth_token;
  if (document.activeElement !== realHttpPollSec && ri.http_poll_sec) realHttpPollSec.value = String(ri.http_poll_sec);
  realHttpEnabled.checked = Boolean(ri.http_enabled);

  if (isSim && ds.sim_online && ds.sim_info) {
    const pumps = (ds.sim_info.pumps || []).map((p) => `${p.device_id}(${p.display_name})`).join("、");
    simStatusCard.textContent = `已接入无头测试工具 ${ds.sim_url} · 1 秒/帧 SSE 演进中 · 虚拟设备：${pumps}`;
  } else if (isSim) {
    simStatusCard.textContent = `当前端口范围内未检测到在线测试工具，请先运行 .venv/Scripts/python.exe scripts/dev_workbench.py 后点击扫描`;
  }

  const devs = appState.realDevices || [];
  if (regDevicesTable) regDevicesTable.hidden = devs.length === 0;
  if (syncAllDevicesBtn) syncAllDevicesBtn.hidden = devs.length === 0;
  regDevicesEmpty.hidden = devs.length > 0;
  regDevicesTbody.replaceChildren(
    ...devs.map((dev) => {
      const tr = document.createElement("tr");
      const syncInfo = dev.source_db_url
        ? `${dev.sync_enabled ? "定时拉取" : "手动拉取"} · ${dev.source_table || "scada_telemetry"} (${dev.last_sync_status || "IDLE"})`
        : "网关推送 / 外部 HTTP";
      const modeText = dev.operational_mode === "MAINTENANCE" ? "检修挂牌" : (dev.operational_mode === "STANDBY" ? "备用停机" : "正常监测");

      tr.append(
        el("td", "num", dev.device_id),
        el("td", "", `${dev.display_name || "—"}${dev.location ? ` · ${dev.location}` : ""}`),
        el("td", "", modeText),
        el("td", "muted num", syncInfo),
        el("td", "num", String(dev.point_count || 0))
      );

      const tdAct = el("td", "toolbar-actions");
      const cfgBtn = el("button", "btn-secondary btn-sm", "配置");
      cfgBtn.addEventListener("click", () => openDeviceConfigDialog(dev));
      tdAct.appendChild(cfgBtn);

      if (dev.source_db_url) {
        const sBtn = el("button", "btn-secondary btn-sm", "同步");
        sBtn.addEventListener("click", async () => {
          await consoleFetch(`/api/console/devices/${encodeURIComponent(dev.device_id)}/sync`, { method: "POST" });
          await refreshRealDevicesList();
          renderDatasourceSettings();
        });
        tdAct.appendChild(sBtn);
      }

      const delBtn = el("button", "btn-danger btn-sm", "删除");
      delBtn.addEventListener("click", async () => {
        if (!window.confirm(`确认删除真实设备 ${dev.device_id}？`)) return;
        const purge = dev.point_count > 0 ? window.confirm("是否同时清空该设备的历史遥测与报警记录？") : false;
        await consoleFetch(`/api/console/devices/${encodeURIComponent(dev.device_id)}?purge_telemetry=${purge}`, { method: "DELETE" });
        await refreshRealDevicesList();
        renderDatasourceSettings();
      });
      tdAct.appendChild(delBtn);

      tr.appendChild(tdAct);
      return tr;
    })
  );
}

datasourceModeSwitch.addEventListener("click", async (ev) => {
  const b = ev.target.closest("button[data-dsmode]");
  if (!b) return;
  const mode = b.dataset.dsmode;
  showDatasourceMsg(mode === "SIMULATOR" ? "正在自动查找端口范围内的测试工具…" : "正在切换至真实数据接口…");
  const res = await consoleFetch("/api/console/settings/datasource", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      mode,
      sim_port_start: Number(simPortStart.value || 8768),
      sim_port_end: Number(simPortEnd.value || 8778),
    }),
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    showDatasourceMsg(body.detail || "切换失败");
    return;
  }
  appState.settings = body;
  appState.selectedDeviceId = "";
  appState.userPickedDevice = false;
  if (body.devices) appState.devices = body.devices;
  if (body.alerts) applyAlertsPayload(body.alerts);
  syncHeaderControls();
  renderDatasourceSettings();
  showDatasourceMsg(mode === "SIMULATOR" ? `已切换为测试工具域（${body.sim_url}），真实数据不受影响` : "已切换为真实数据接口域");
});

scanSimBtn.addEventListener("click", async () => {
  showDatasourceMsg("正在扫描指定端口范围内的测试工具…");
  const pStart = Number(simPortStart.value || 8768);
  const pEnd = Number(simPortEnd.value || 8778);
  const scanRes = await consoleFetch("/api/console/settings/scan-simulators", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ port_start: pStart, port_end: pEnd }),
  });
  const scanData = await scanRes.json().catch(() => ({}));
  if (!scanRes.ok) {
    showDatasourceMsg(scanData.detail || "扫描失败");
    return;
  }
  const list = scanData.discovered || [];
  if (list.length === 0) {
    showDatasourceMsg(`127.0.0.1:${scanData.port_start}-${scanData.port_end} 内未发现运行中的测试工具`);
    return;
  }
  const swRes = await consoleFetch("/api/console/settings/datasource", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      mode: "SIMULATOR",
      sim_port_start: scanData.port_start,
      sim_port_end: scanData.port_end,
      sim_url: list[0].url,
    }),
  });
  const swData = await swRes.json().catch(() => ({}));
  if (swRes.ok) {
    appState.settings = swData;
    appState.selectedDeviceId = "";
    appState.userPickedDevice = false;
    if (swData.devices) appState.devices = swData.devices;
    if (swData.alerts) applyAlertsPayload(swData.alerts);
    syncHeaderControls();
    renderDatasourceSettings();
    showDatasourceMsg(`已自动接入测试工具 ${list[0].url}`);
  } else {
    showDatasourceMsg(swData.detail || "接入失败");
  }
});

realDbProbeBtn.addEventListener("click", async () => {
  realDbProbeBox.hidden = false;
  realDbImportBtn.hidden = true;
  realDbProbeBox.textContent = "正在连接测试外部数据库…";
  const res = await consoleFetch("/api/console/settings/real-interface/db-probe", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      db_url: realDbUrl.value.trim(),
      table_name: realDbTable.value.trim() || "scada_telemetry",
    }),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    realDbProbeBox.textContent = data.detail || "连接失败";
    return;
  }
  const devs = data.devices || [];
  realDbProbeBox.replaceChildren(
    el("div", "num", `连接成功 · 表 ${data.resolved_table} · ${data.matching_rows} 行 (${(data.min_time || "").slice(5, 16)} ~ ${(data.max_time || "").slice(5, 16)})`)
  );
  if (devs.length > 0) {
    const listWrap = el("div", "probe-dev-list");
    for (const did of devs) {
      const lbl = el("label", "probe-dev-check num");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = true;
      cb.value = did;
      lbl.append(cb, document.createTextNode(did));
      listWrap.appendChild(lbl);
    }
    realDbProbeBox.appendChild(listWrap);
    realDbImportBtn.hidden = false;
  } else {
    realDbProbeBox.appendChild(el("span", "muted", "该源表不含 device_id 列，可在下方手工台账填入设备位号并绑定该库 URL"));
  }
});

realDbImportBtn.addEventListener("click", async () => {
  const checked = Array.from(realDbProbeBox.querySelectorAll("input[type='checkbox']:checked")).map((c) => c.value);
  if (checked.length === 0) return;
  showDatasourceMsg("正在导入选中设备并执行首次历史增量同步…");
  const res = await consoleFetch("/api/console/settings/real-interface/db-import", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      db_url: realDbUrl.value.trim(),
      table_name: realDbTable.value.trim() || "scada_telemetry",
      device_ids: checked,
      sync_interval_sec: Number(realDbInterval.value || 5),
      sync_enabled: true,
    }),
  });
  const data = await res.json().catch(() => ({}));
  if (res.ok) {
    appState.realDevices = data.devices || [];
    if (appState.settings.data_source_mode === "REAL") appState.devices = appState.realDevices;
    renderDatasourceSettings();
    showDatasourceMsg(`已成功接入 ${data.imported?.length || checked.length} 台真实设备并完成首次同步`);
  } else {
    showDatasourceMsg(data.detail || "导入失败");
  }
});

realHttpSaveBtn.addEventListener("click", async () => {
  realHttpStatus.textContent = "测试保存中…";
  const res = await consoleFetch("/api/console/settings/real-interface/http", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      http_url: realHttpUrl.value.trim(),
      auth_header: realHttpHeader.value.trim() || "Authorization",
      auth_token: realHttpToken.value.trim(),
      poll_sec: Number(realHttpPollSec.value || 5),
      enabled: realHttpEnabled.checked,
      test_now: Boolean(realHttpUrl.value.trim()),
    }),
  });
  const data = await res.json().catch(() => ({}));
  if (res.ok) {
    appState.settings = data.settings || appState.settings;
    realHttpStatus.textContent = data.detail || "已保存";
  } else {
    realHttpStatus.textContent = data.detail || "校验失败";
  }
});

/* 手工真实设备台账弹窗 */
function openDeviceConfigDialog(dev = null) {
  devRegError.hidden = true;
  testDbStatus.textContent = "";
  regDeviceId.value = dev?.device_id || "";
  regDeviceId.readOnly = Boolean(dev);
  regDisplayName.value = dev?.display_name || "";
  regLocation.value = dev?.location || "";
  regOpMode.value = dev?.operational_mode || "ACTIVE";
  regSourceUrl.value = dev?.source_db_url || "";
  regSourceTable.value = dev?.source_table || "scada_telemetry";
  regSyncInterval.value = String(dev?.sync_interval_sec || 5);
  regSyncEnabled.checked = Boolean(dev?.sync_enabled);
  devRegDialog.showModal();
}

addDeviceBtn.addEventListener("click", () => openDeviceConfigDialog(null));
closeDevRegBtn.addEventListener("click", () => devRegDialog.close());
cancelDevRegBtn.addEventListener("click", () => devRegDialog.close());

testDbConnBtn.addEventListener("click", async () => {
  testDbStatus.textContent = "校验中…";
  const res = await consoleFetch("/api/console/devices/test-db", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      source_db_url: regSourceUrl.value.trim(),
      source_table: regSourceTable.value.trim() || "scada_telemetry",
      device_id: regDeviceId.value.trim(),
    }),
  });
  const d = await res.json().catch(() => ({}));
  if (res.ok) {
    testDbStatus.textContent = `连接成功 · ${d.matching_rows} 行 (${(d.min_time || "").slice(5, 16)} ~ ${(d.max_time || "").slice(5, 16)})`;
  } else {
    testDbStatus.textContent = d.detail || "连接失败";
  }
});

devRegForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  devRegError.hidden = true;
  const res = await consoleFetch("/api/console/devices", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      device_id: regDeviceId.value.trim(),
      display_name: regDisplayName.value.trim(),
      location: regLocation.value.trim(),
      operational_mode: regOpMode.value,
      source_db_url: regSourceUrl.value.trim(),
      source_table: regSourceTable.value.trim() || "scada_telemetry",
      sync_enabled: regSyncEnabled.checked,
      sync_interval_sec: Number(regSyncInterval.value || 5),
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    devRegError.textContent = err.detail || "保存失败";
    devRegError.hidden = false;
    return;
  }
  const d = await res.json();
  appState.realDevices = d.devices || [];
  if (appState.settings.data_source_mode === "REAL") appState.devices = appState.realDevices;
  devRegDialog.close();
  renderDatasourceSettings();
});

syncAllDevicesBtn.addEventListener("click", async () => {
  const res = await consoleFetch("/api/console/devices/sync-all", { method: "POST" });
  if (res.ok) {
    const d = await res.json();
    appState.realDevices = d.devices || [];
    if (appState.settings.data_source_mode === "REAL") {
      appState.devices = appState.realDevices;
      applyAlertsPayload(d.alerts);
    }
    renderDatasourceSettings();
    showDatasourceMsg("已完成真实外部数据库全量增量同步");
  }
});

/* 手机终端连接 */
function renderMobileConnection() {
  const conn = appState.connection;
  if (!conn) return;
  pairQrBox.innerHTML = conn.pair_qr_svg || "";
  apkQrBox.innerHTML = conn.apk_qr_svg || "";
  if (!conn.apk_ready) {
    apkQrCaption.textContent = "APK 未构建";
  } else if (conn.apk_up_to_date === false) {
    apkQrCaption.textContent = `安卓 APK · v${conn.apk_version} (需重编)`;
  } else {
    apkQrCaption.textContent = `安卓 APK · v${conn.apk_version}`;
  }

  const masked = conn.lan_key ? `${conn.lan_key.slice(0, 4)}••••${conn.lan_key.slice(-4)}` : "—";
  const rows = [
    ["局域网地址", conn.lan_url],
    ["访问密钥", appState.keyVisible ? conn.lan_key : masked],
    ["配对直链", conn.pair_url],
    ["APK 下载", conn.apk_url],
  ];
  lanKvList.replaceChildren(
    ...rows.map(([k, v]) => {
      const r = el("div", "kv-row");
      r.append(el("span", "muted", k), el("span", "num", v || "—"));
      return r;
    })
  );
  toggleKeyBtn.textContent = appState.keyVisible ? "隐藏密钥" : "显示密钥";

  const sessions = appState.sessions || [];
  const hasPrunable = sessions.some((s) => s.status !== "ACTIVE" || ["127.0.0.1", "::1", "localhost"].includes(s.ip));
  if (pruneSessionsBtn) pruneSessionsBtn.hidden = !hasPrunable;
  if (sessionsTable) sessionsTable.hidden = sessions.length === 0;
  sessionsEmpty.hidden = sessions.length > 0;
  sessionsTbody.replaceChildren(
    ...sessions.map((s) => {
      const tr = document.createElement("tr");
      const termText = s.device_label ? `${s.device_label} · ${s.session_id}` : (s.device_id || s.session_id);
      tr.append(
        el("td", "num", termText),
        el("td", "num", s.ip || "—"),
        el("td", "", s.status === "ACTIVE" ? "在线" : "已下线")
      );
      const tdAct = document.createElement("td");
      const acts = el("div", "toolbar-actions");
      if (s.status === "ACTIVE") {
        const kBtn = el("button", "btn-danger btn-sm", "下线");
        kBtn.type = "button";
        kBtn.addEventListener("click", async () => {
          const r = await consoleFetch(`/api/console/mobile/sessions/${encodeURIComponent(s.session_id)}/kick`, { method: "POST" });
          if (r.ok) {
            appState.sessions = (await r.json()).sessions || [];
            renderMobileConnection();
            renderAssistantStatus();
          }
        });
        acts.appendChild(kBtn);
      }
      const dBtn = el("button", "btn-secondary btn-sm", "删除");
      dBtn.type = "button";
      dBtn.addEventListener("click", async () => {
        const r = await consoleFetch(`/api/console/mobile/sessions/${encodeURIComponent(s.session_id)}`, { method: "DELETE" });
        if (r.ok) {
          appState.sessions = (await r.json()).sessions || [];
          renderMobileConnection();
          renderAssistantStatus();
        }
      });
      acts.appendChild(dBtn);
      tdAct.appendChild(acts);
      tr.appendChild(tdAct);
      return tr;
    })
  );
}

if (pruneSessionsBtn) {
  pruneSessionsBtn.addEventListener("click", async () => {
    pruneSessionsBtn.disabled = true;
    try {
      const r = await consoleFetch("/api/console/mobile/sessions/prune?include_loopback=true", { method: "POST" });
      if (r.ok) {
        appState.sessions = (await r.json()).sessions || [];
        renderMobileConnection();
        renderAssistantStatus();
      }
    } finally {
      pruneSessionsBtn.disabled = false;
    }
  });
}

toggleKeyBtn.addEventListener("click", () => {
  appState.keyVisible = !appState.keyVisible;
  renderMobileConnection();
});

copyPairBtn.addEventListener("click", async () => {
  if (!appState.connection?.pair_url) return;
  try {
    await navigator.clipboard.writeText(appState.connection.pair_url);
    copyPairBtn.textContent = "已复制";
    setTimeout(() => { copyPairBtn.textContent = "复制配对链接"; }, 1200);
  } catch { /* ignore */ }
});

openRotateBtn.addEventListener("click", () => {
  rotateError.hidden = true;
  customKeyInput.value = "";
  rotateDialog.showModal();
});
closeRotateBtn.addEventListener("click", () => rotateDialog.close());
cancelRotateBtn.addEventListener("click", () => rotateDialog.close());

confirmRotateBtn.addEventListener("click", async () => {
  rotateError.hidden = true;
  const res = await consoleFetch("/api/console/lan/rotate-key", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ new_key: customKeyInput.value.trim() }),
  });
  const d = await res.json().catch(() => ({}));
  if (!res.ok) {
    rotateError.textContent = d.detail || "更换失败";
    rotateError.hidden = false;
    return;
  }
  appState.connection = d.connection;
  appState.sessions = d.sessions || [];
  appState.keyVisible = true;
  renderMobileConnection();
  rotateDialog.close();
});

/* 智能助理后台 */
function renderAssistantStatus() {
  const a = appState.assistant || {};
  const providerLabel = a.llm_provider_label || appState.llm?.active_label || "DeepSeek";
  const modelLabel = a.llm_model || appState.llm?.active_model || "deepseek-flash";
  const cells = [
    ["后台引擎状态", a.status === "READY" ? "运行就绪" : "待配置 API Key"],
    ["当前厂商", providerLabel],
    ["推理模型", modelLabel],
    ["知识库向量块", `${Number(a.kb_chunks || 0).toLocaleString()} 块`],
    ["进行中诊断", `${Number(a.active_jobs || 0)} 项`],
    ["已留存存档", `${Number(a.archives_count || 0)} 份`],
    ["已接入终端数", `${(appState.sessions || []).filter((s) => s.status === "ACTIVE").length} 台`],
  ];
  assistantKvList.replaceChildren(
    ...cells.map(([k, v]) => {
      const c = el("div", "metric-cell");
      c.append(el("span", "", k), el("strong", "", v));
      return c;
    })
  );
}

/* 模型厂商 Base URL 与密钥配置 */
function _findLlmProvider(providerId) {
  const list = appState.llm?.providers || [];
  return list.find((p) => p.id === providerId) || list[0] || null;
}

function showLlmConfigMsg(text, isError = false) {
  if (!llmConfigMsg) return;
  llmConfigMsg.textContent = text || "";
  llmConfigMsg.classList.toggle("is-error", Boolean(isError));
  llmConfigMsg.hidden = !text;
}

function _syncFieldValidationAria(inputEl, forceInvalid = false) {
  if (!inputEl) return true;
  const isValid = inputEl.validity.valid;
  const shouldFlag = forceInvalid ? !isValid : (inputEl.matches(":user-invalid") || inputEl.classList.contains("user-invalid-fallback")) && !isValid;
  inputEl.classList.toggle("user-invalid-fallback", shouldFlag);
  inputEl.setAttribute("aria-invalid", shouldFlag ? "true" : "false");
  const errId = inputEl.dataset?.error;
  if (errId) {
    const ids = (inputEl.getAttribute("aria-describedby") || "").split(/\s+/).filter((id) => id && id !== errId);
    if (shouldFlag) ids.push(errId);
    if (ids.length) inputEl.setAttribute("aria-describedby", ids.join(" "));
    else inputEl.removeAttribute("aria-describedby");
  }
  return isValid;
}

function _resetLlmValidationState() {
  for (const field of [llmBaseUrlInput, llmModelInput]) {
    if (!field) continue;
    field.classList.remove("user-invalid-fallback");
    field.setAttribute("aria-invalid", "false");
    const errId = field.dataset?.error;
    if (errId) {
      const ids = (field.getAttribute("aria-describedby") || "").split(/\s+/).filter((id) => id && id !== errId);
      if (ids.length) field.setAttribute("aria-describedby", ids.join(" "));
      else field.removeAttribute("aria-describedby");
    }
  }
}

function populateLlmFormForProvider(providerId, { preserveDirty = false } = {}) {
  const p = _findLlmProvider(providerId);
  if (!p) return;
  appState.selectedLlmProvider = p.id;
  if (preserveDirty && appState.llmFormDirty) return;

  if (llmBaseUrlInput) {
    llmBaseUrlInput.value = p.base_url || "";
    llmBaseUrlInput.placeholder = p.default_base_url || "https://api.example.com/v1";
  }
  if (llmApiKeyInput) {
    llmApiKeyInput.value = "";
    llmApiKeyInput.placeholder = p.has_api_key
      ? `已配置 ${p.api_key_masked}（留空保持不变）`
      : "输入 API Key";
  }
  if (llmApiKeyLabel) {
    const srcTag = p.key_source === "saved" ? "已保存" : (p.key_source === "env" ? "环境变量" : "未配置");
    llmApiKeyLabel.textContent = p.has_api_key ? `API Key（${srcTag} ${p.api_key_masked}）` : "API Key（未配置）";
  }
  if (llmModelInput) {
    llmModelInput.value = p.model || "";
    llmModelInput.placeholder = p.default_model || "模型名称";
  }
  if (llmModelOptions) {
    llmModelOptions.replaceChildren(
      ...(p.model_suggestions || []).map((m) => {
        const opt = document.createElement("option");
        opt.value = m;
        return opt;
      })
    );
  }
  if (llmVisionModelInput) {
    llmVisionModelInput.value = p.vision_model || "";
    llmVisionModelInput.placeholder = p.default_vision_model || "留空默认同推理模型";
  }
  if (llmVisionOptions) {
    llmVisionOptions.replaceChildren(
      ...(p.vision_suggestions || []).map((m) => {
        const opt = document.createElement("option");
        opt.value = m;
        return opt;
      })
    );
  }
  if (llmResetUrlBtn) {
    llmResetUrlBtn.hidden = !p.default_base_url;
  }
  if (llmClearKeyBtn) {
    llmClearKeyBtn.hidden = !p.has_saved_key;
  }
  appState.llmKeyVisible = false;
  if (llmApiKeyInput) llmApiKeyInput.type = "password";
  if (llmKeyToggleBtn) {
    llmKeyToggleBtn.setAttribute("aria-pressed", "false");
    llmKeyToggleBtn.setAttribute("aria-label", "显示密钥");
    llmKeyToggleBtn.textContent = "显示";
  }
  appState.llmFormDirty = false;
  _resetLlmValidationState();
}

function renderLlmSettings({ preserveDirty = true } = {}) {
  const llm = appState.llm;
  if (!llm || !llmProviderChips) return;

  if (llmActivePill) {
    const statusTxt = llm.active_configured
      ? `${llm.active_label} · ${llm.active_model || "—"}`
      : `${llm.active_label} · 待配置密钥`;
    llmActivePill.textContent = statusTxt;
  }

  const targetId = appState.selectedLlmProvider || llm.active_provider || llm.providers?.[0]?.id || "deepseek";
  appState.selectedLlmProvider = targetId;

  llmProviderChips.replaceChildren(
    ...(llm.providers || []).map((p) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chip llm-provider-chip";
      btn.dataset.provider = p.id;
      btn.setAttribute("aria-pressed", String(p.id === targetId));
      const dot = el("span", `llm-provider-dot${p.has_api_key ? " is-ready" : ""}`);
      dot.setAttribute("aria-hidden", "true");
      btn.append(dot, document.createTextNode(p.label));
      if (p.is_active) {
        btn.append(el("span", "llm-active-tag", "生效"));
      }
      return btn;
    })
  );

  populateLlmFormForProvider(targetId, { preserveDirty });
}

async function submitLlmConfig({ activate = false, clearApiKey = false } = {}) {
  const pid = appState.selectedLlmProvider || appState.llm?.active_provider || "deepseek";
  showLlmConfigMsg("");

  if (!clearApiKey) {
    const baseOk = _syncFieldValidationAria(llmBaseUrlInput, true);
    const modelOk = _syncFieldValidationAria(llmModelInput, true);
    if (!baseOk) {
      llmBaseUrlInput?.focus();
      return;
    }
    if (!modelOk) {
      llmModelInput?.focus();
      return;
    }
  }

  const busyBtn = clearApiKey ? llmClearKeyBtn : (activate ? llmSaveActivateBtn : llmSaveOnlyBtn);
  const origLabel = busyBtn ? busyBtn.textContent : "";
  for (const b of [llmSaveActivateBtn, llmSaveOnlyBtn, llmTestBtn, llmClearKeyBtn]) {
    if (b) b.disabled = true;
  }
  if (busyBtn) busyBtn.textContent = clearApiKey ? "清除中…" : "保存中…";

  try {
    const res = await consoleFetch("/api/console/settings/llm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        provider_id: pid,
        base_url: llmBaseUrlInput?.value.trim() ?? "",
        api_key: clearApiKey ? "" : (llmApiKeyInput?.value.trim() ?? ""),
        clear_api_key: clearApiKey,
        model: llmModelInput?.value.trim() ?? "",
        vision_model: llmVisionModelInput?.value.trim() ?? "",
        activate,
      }),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) {
      showLlmConfigMsg(body.detail || "保存失败", true);
      return;
    }
    appState.llm = body.llm;
    appState.assistant = body.assistant || appState.assistant;
    appState.llmFormDirty = false;
    renderAssistantStatus();
    renderLlmSettings({ preserveDirty: false });
    const p = _findLlmProvider(pid);
    const label = p?.label || pid;
    const msg = clearApiKey
      ? `已清除 ${label} 保存的密钥`
      : (activate ? `已保存并启用 ${label}（${p?.model || ""}）` : `已保存 ${label} 配置`);
    showLlmConfigMsg(msg, false);
  } catch {
    showLlmConfigMsg("保存请求失败，请检查本机服务连接", true);
  } finally {
    for (const b of [llmSaveActivateBtn, llmSaveOnlyBtn, llmTestBtn, llmClearKeyBtn]) {
      if (b) b.disabled = false;
    }
    if (busyBtn) busyBtn.textContent = origLabel;
  }
}

async function testCurrentLlmProvider() {
  const pid = appState.selectedLlmProvider || appState.llm?.active_provider || "deepseek";
  showLlmConfigMsg("");
  const baseOk = _syncFieldValidationAria(llmBaseUrlInput, true);
  const modelOk = _syncFieldValidationAria(llmModelInput, true);
  if (!baseOk) {
    llmBaseUrlInput?.focus();
    return;
  }
  if (!modelOk) {
    llmModelInput?.focus();
    return;
  }

  if (llmTestBtn) {
    llmTestBtn.disabled = true;
    llmTestBtn.textContent = "测试中…";
  }
  try {
    const res = await consoleFetch("/api/console/settings/llm/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        provider_id: pid,
        base_url: llmBaseUrlInput?.value.trim() ?? "",
        api_key: llmApiKeyInput?.value.trim() ?? "",
        model: llmModelInput?.value.trim() ?? "",
      }),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) {
      showLlmConfigMsg(body.detail || "连接测试失败", true);
      return;
    }
    showLlmConfigMsg(body.detail || (body.ok ? "连通正常" : "连接失败"), !body.ok);
  } catch {
    showLlmConfigMsg("测试请求失败，请检查本机服务连接", true);
  } finally {
    if (llmTestBtn) {
      llmTestBtn.disabled = false;
      llmTestBtn.textContent = "测试连接";
    }
  }
}

if (llmProviderChips) {
  llmProviderChips.addEventListener("click", (ev) => {
    const btn = ev.target.closest("button[data-provider]");
    if (!btn) return;
    const pid = btn.dataset.provider;
    if (!pid) return;
    appState.selectedLlmProvider = pid;
    appState.llmFormDirty = false;
    showLlmConfigMsg("");
    renderLlmSettings({ preserveDirty: false });
  });
}

if (llmProviderForm) {
  llmProviderForm.addEventListener("submit", (ev) => {
    ev.preventDefault();
    submitLlmConfig({ activate: true, clearApiKey: false });
  });
  for (const field of [llmBaseUrlInput, llmApiKeyInput, llmModelInput, llmVisionModelInput]) {
    if (!field) continue;
    field.addEventListener("input", () => {
      appState.llmFormDirty = true;
      if (field === llmBaseUrlInput || field === llmModelInput) {
        if (field.getAttribute("aria-invalid") === "true" && field.validity.valid) {
          _syncFieldValidationAria(field, false);
        }
      }
    });
    if (field === llmBaseUrlInput || field === llmModelInput) {
      field.addEventListener("blur", () => {
        if (appState.llmFormDirty) {
          _syncFieldValidationAria(field, !field.validity.valid);
        }
      });
    }
  }
}

if (llmKeyToggleBtn && llmApiKeyInput) {
  llmKeyToggleBtn.addEventListener("click", () => {
    appState.llmKeyVisible = !appState.llmKeyVisible;
    llmApiKeyInput.type = appState.llmKeyVisible ? "text" : "password";
    llmKeyToggleBtn.setAttribute("aria-pressed", String(appState.llmKeyVisible));
    llmKeyToggleBtn.setAttribute("aria-label", appState.llmKeyVisible ? "隐藏密钥" : "显示密钥");
    llmKeyToggleBtn.textContent = appState.llmKeyVisible ? "隐藏" : "显示";
  });
}

if (llmSaveOnlyBtn) {
  llmSaveOnlyBtn.addEventListener("click", () => submitLlmConfig({ activate: false, clearApiKey: false }));
}

if (llmTestBtn) {
  llmTestBtn.addEventListener("click", () => testCurrentLlmProvider());
}

if (llmResetUrlBtn) {
  llmResetUrlBtn.addEventListener("click", () => {
    const p = _findLlmProvider(appState.selectedLlmProvider);
    if (!p || !p.default_base_url || !llmBaseUrlInput) return;
    llmBaseUrlInput.value = p.default_base_url;
    appState.llmFormDirty = true;
    _syncFieldValidationAria(llmBaseUrlInput, false);
  });
}

if (llmClearKeyBtn) {
  llmClearKeyBtn.addEventListener("click", () => submitLlmConfig({ activate: false, clearApiKey: true }));
}

async function refreshArchives() {
  try {
    const res = await consoleFetch("/api/console/archives");
    if (!res.ok) return;
    appState.archives = await res.json();
    if (archivesTable) archivesTable.hidden = appState.archives.length === 0;
    archivesEmpty.hidden = appState.archives.length > 0;
    archivesTbody.replaceChildren(
      ...appState.archives.map((arc) => {
        const tr = document.createElement("tr");
        tr.style.cursor = "pointer";
        tr.addEventListener("click", () => openArchiveDetail(arc.trace_id));
        tr.append(
          el("td", "num", `${(arc.archived_at || "").slice(5, 19).replace("T", " ")} · ${arc.trace_id}`),
          el("td", "num", arc.device_id || "—"),
          el("td", "", arc.headline || "—"),
          el("td", "", `${arc.failure_mode || "—"} (${arc.alert_severity || "NONE"})`),
          el("td", "num", `${arc.turn_count || 1} 轮`)
        );
        return tr;
      })
    );
  } catch { /* ignore */ }
}

async function openArchiveDetail(traceId) {
  archiveDetailBody.replaceChildren(el("p", "muted", "加载中…"));
  archiveDetailDialog.showModal();
  const res = await consoleFetch(`/api/console/archives/${encodeURIComponent(traceId)}`);
  if (!res.ok) {
    archiveDetailBody.replaceChildren(el("p", "form-error", "读取存档详情失败"));
    return;
  }
  const d = await res.json();
  const turns = d.state?.session?.turns || d.turns || [];
  archiveDetailBody.replaceChildren(
    el("div", "num", `设备 ${d.summary?.device_id || "—"}`),
    ...turns.map((t) => {
      const box = el("div", "panel-card");
      box.append(
        el("strong", "", `第 ${t.turn_index} 轮 · ${t.engineer_input || ""}`),
        el("p", "", t.assistant_reply || "")
      );
      if (Array.isArray(t.logic_chain) && t.logic_chain.length > 0) {
        const kindMap = { OBSERVATION: "现象", INFERENCE: "机理", ACTION: "措施" };
        const chainList = el("ol", "");
        chainList.style.margin = "8px 0 0";
        chainList.style.paddingLeft = "20px";
        t.logic_chain.forEach((node) => {
          const li = el("li", "");
          li.style.marginBottom = "6px";
          const kLabel = kindMap[String(node.kind || "").toUpperCase()] || node.kind || "";
          li.appendChild(el("div", "", `${kLabel ? `[${kLabel}] ` : ""}${node.claim || ""}`));
          if (Array.isArray(node.bindings) && node.bindings.length > 0) {
            const bTxt = node.bindings
              .map((b) => `${b.target_label || b.source_id}${b.quote_span ? `：「${b.quote_span}」` : ""}`)
              .join(" ； ");
            li.appendChild(el("div", "muted num", `依据 → ${bTxt}`));
          }
          chainList.appendChild(li);
        });
        box.appendChild(chainList);
      }
      return box;
    })
  );
}
closeArcDetBtn.addEventListener("click", () => archiveDetailDialog.close());
exportLogsBtn.addEventListener("click", () => window.open("/api/console/logs/export.csv", "_blank"));

/* ---------------- 数据加载与低频报警角标同步（曲线纯靠 SSE 增量驱动） ---------------- */
async function refreshRealDevicesList() {
  try {
    const res = await consoleFetch("/api/console/real-devices");
    if (res.ok) appState.realDevices = await res.json();
  } catch { /* ignore */ }
}

async function refreshSettings() {
  try {
    const [setRes, realDevRes] = await Promise.all([
      consoleFetch("/api/console/settings"),
      consoleFetch("/api/console/real-devices"),
    ]);
    if (setRes.ok) {
      const d = await setRes.json();
      appState.settings = d;
      appState.connection = d.connection;
      appState.sessions = d.sessions || [];
      appState.assistant = d.assistant;
      if (d.llm) appState.llm = d.llm;
    }
    if (realDevRes.ok) appState.realDevices = await realDevRes.json();
    syncHeaderControls();
    renderDatasourceSettings();
    renderMobileConnection();
    renderAssistantStatus();
    renderLlmSettings({ preserveDirty: true });
  } catch { /* ignore */ }
}

async function bootstrap() {
  syncHeaderControls();
  try {
    const res = await consoleFetch("/api/console/bootstrap");
    if (!res.ok) return;
    const boot = await res.json();
    versionEl.textContent = `v${boot.version || "0.30.0"}`;
    appState.devices = boot.devices || [];
    appState.realDevices = boot.real_devices || [];
    appState.connection = boot.connection;
    appState.sessions = boot.sessions || [];
    appState.settings = boot.settings || appState.settings;
    syncHeaderControls();
    applyAlertsPayload(boot.alerts);
    populateDeviceSelectors();
  } catch {
    ticketsStatusPill.textContent = "未能连接本机服务端";
  }
  setInterval(() => {
    if (document.visibilityState !== "hidden") {
      refreshTickets();
    }
  }, 3000);
}

/* ---------------- 默认显示范围保存 ---------------- */
function showDisplaySettingsMsg(text) {
  if (!displaySettingsMsg) return;
  displaySettingsMsg.textContent = text;
  displaySettingsMsg.hidden = !text;
}

async function saveDefaultWindowMinutes(minVal) {
  const clean = Math.max(1, Math.min(1440, Math.round(Number(minVal || 15))));
  const res = await consoleFetch("/api/console/settings/display", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ default_window_minutes: clean }),
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    showDisplaySettingsMsg(body.detail || "保存失败");
    return;
  }
  appState.settings = body;
  renderDatasourceSettings();
  const nextSpan = getDefaultSpanMs();
  for (const ch of appState.channelSchemas) {
    const st = chartStates.get(ch.key);
    if (st && st.followLive) st.spanMs = nextSpan;
  }
  if (appState.activeView === "devices") initDeviceHistoryAndStream();
  showDisplaySettingsMsg(`已保存默认显示范围：${clean} 分钟（新建/复位图表与当前实时窗生效）`);
}

if (defaultWindowPresets) {
  defaultWindowPresets.addEventListener("click", (ev) => {
    const b = ev.target.closest("button[data-winmin]");
    if (!b) return;
    if (defaultWindowMinutes) defaultWindowMinutes.value = b.dataset.winmin;
    saveDefaultWindowMinutes(b.dataset.winmin);
  });
}

if (saveDisplaySettingsBtn) {
  saveDisplaySettingsBtn.addEventListener("click", () => {
    saveDefaultWindowMinutes(defaultWindowMinutes?.value || 15);
  });
}

/* ---------------- 测试模式圆形工具箱按钮（真实模式下严格隐藏） ---------------- */
function getActiveTargetDeviceId() {
  return appState.selectedDeviceId || appState.devices[0]?.device_id || "PUMP-IS100-80-160-01";
}

async function sendSimulatorAction(payload) {
  if (simwMsg) {
    simwMsg.hidden = false;
    simwMsg.textContent = "执行中…";
  }
  const res = await consoleFetch("/api/console/settings/simulator/action", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (simwMsg) {
      simwMsg.hidden = false;
      simwMsg.textContent = data.detail || "模拟指令执行失败";
    }
    return null;
  }
  if (data.ping) appState.settings.sim_info = data.ping;
  if (Array.isArray(data.devices)) {
    appState.devices = data.devices;
    populateDeviceSelectors();
    updateDeviceStatusBar();
  }
  if (data.alerts) applyAlertsPayload(data.alerts);
  renderSimFloatingWidget();
  if (simwMsg) {
    simwMsg.hidden = false;
    simwMsg.textContent = "已应用并刷新现场";
  }
  if (payload.action === "reset_plant" || payload.action === "apply_scenario") {
    if (payload.device_id) {
      appState.selectedDeviceId = payload.device_id;
      appState.userPickedDevice = true;
      populateDeviceSelectors();
      updateDeviceStatusBar();
    }
    for (const ch of appState.channelSchemas) {
      const st = chartStates.get(ch.key);
      if (!st) continue;
      st.points = [];
      st.followLive = true;
      st.liveLagMs = 0;
      st.axisPinnedRight = true;
      st.axisRatio = 1.0;
      st.yBounds = null;
    }
    if (appState.activeView === "devices") {
      initDeviceHistoryAndStream();
    }
  }
  return data;
}

function updateSimPanelPlacement() {
  if (!simwFab || !simwPanel) return;
  const r = simwFab.getBoundingClientRect();
  simwPanel.classList.toggle("open-down", r.top < 320);
  simwPanel.classList.toggle("open-right", r.left < 360 && (window.innerWidth - r.right) > 360);
}

function renderSimFloatingWidget() {
  if (!simFloatingWidget) return;
  const ds = appState.settings || {};
  const isSim = ds.data_source_mode === "SIMULATOR";
  simFloatingWidget.hidden = !isSim;
  if (!isSim) {
    appState.simWidgetOpen = false;
    if (simwPanel) simwPanel.hidden = true;
    if (simwFab) simwFab.setAttribute("aria-expanded", "false");
    return;
  }

  const info = ds.sim_info || {};
  const paused = Boolean(info.paused);
  if (simwFabDot) {
    simwFabDot.className = !ds.sim_online ? "simw-fab-dot is-offline" : (paused ? "simw-fab-dot is-paused" : "simw-fab-dot");
  }
  if (simwPanel) {
    simwPanel.hidden = !appState.simWidgetOpen;
    if (appState.simWidgetOpen) updateSimPanelPlacement();
  }
  if (simwFab) {
    simwFab.setAttribute("aria-expanded", String(Boolean(appState.simWidgetOpen)));
  }

  const scenarios = Array.isArray(info.scenarios) ? info.scenarios : [];
  if (simwScenarioChips) {
    simwScenarioChips.replaceChildren(
      ...scenarios.map((sc) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "chip";
        b.textContent = sc.label;
        b.setAttribute("aria-pressed", String(info.active_scenario === sc.id));
        b.addEventListener("click", () => {
          sendSimulatorAction({
            action: "apply_scenario",
            scenario_id: sc.id,
            device_id: getActiveTargetDeviceId(),
          });
        });
        return b;
      })
    );
  }

  const sisTpls = Array.isArray(info.sis_templates) ? info.sis_templates : [];
  if (simwSisChips) {
    simwSisChips.replaceChildren(
      ...sisTpls.map((tpl) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "chip";
        b.textContent = `+ ${tpl.title}`;
        b.addEventListener("click", () => {
          sendSimulatorAction({
            action: "send_sis_alarm",
            template_id: tpl.id,
            device_id: getActiveTargetDeviceId(),
          });
        });
        return b;
      })
    );
  }

  const activeSis = Array.isArray(info.active_sis_alarms) ? info.active_sis_alarms : [];
  if (simwActiveSis) {
    simwActiveSis.replaceChildren(
      ...activeSis.map((a) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "btn-secondary btn-sm num";
        b.textContent = `消除 ${a.device_id} · ${a.title}`;
        b.addEventListener("click", () => sendSimulatorAction({ action: "clear_sis_alarm", incident_id: a.incident_id }));
        return b;
      })
    );
  }
}

if (simwCloseBtn) {
  simwCloseBtn.addEventListener("click", () => {
    appState.simWidgetOpen = false;
    renderSimFloatingWidget();
  });
}
if (simwResetBtn) {
  simwResetBtn.addEventListener("click", () => {
    sendSimulatorAction({ action: "reset_plant", seed_hours: 12 });
  });
}

if (simwFab && simFloatingWidget) {
  let fabDrag = null;
  simwFab.addEventListener("pointerdown", (ev) => {
    if (ev.button !== 0) return;
    const rect = simFloatingWidget.getBoundingClientRect();
    simwFab.setPointerCapture(ev.pointerId);
    fabDrag = {
      pointerId: ev.pointerId,
      startX: ev.clientX,
      startY: ev.clientY,
      origLeft: rect.left,
      origTop: rect.top,
      movedPx: 0,
    };
  });
  simwFab.addEventListener("pointermove", (ev) => {
    if (!fabDrag || ev.pointerId !== fabDrag.pointerId) return;
    const dx = ev.clientX - fabDrag.startX;
    const dy = ev.clientY - fabDrag.startY;
    fabDrag.movedPx = Math.max(fabDrag.movedPx, Math.hypot(dx, dy));
    if (fabDrag.movedPx <= 4) return;
    simFloatingWidget.style.right = "auto";
    simFloatingWidget.style.bottom = "auto";
    const maxL = Math.max(8, window.innerWidth - 56);
    const maxT = Math.max(8, window.innerHeight - 56);
    simFloatingWidget.style.left = `${Math.max(8, Math.min(maxL, fabDrag.origLeft + dx))}px`;
    simFloatingWidget.style.top = `${Math.max(8, Math.min(maxT, fabDrag.origTop + dy))}px`;
    if (appState.simWidgetOpen) updateSimPanelPlacement();
  });
  simwFab.addEventListener("pointerup", (ev) => {
    if (!fabDrag || ev.pointerId !== fabDrag.pointerId) return;
    const moved = fabDrag.movedPx;
    fabDrag = null;
    if (moved <= 4) {
      appState.simWidgetOpen = !appState.simWidgetOpen;
      renderSimFloatingWidget();
    }
  });
  simwFab.addEventListener("pointercancel", () => { fabDrag = null; });
}

document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape" && appState.simWidgetOpen) {
    appState.simWidgetOpen = false;
    renderSimFloatingWidget();
    simwFab?.focus();
  }
});

// 兼容不支持 <dialog closedby="any"> 的旧内核与 Safari，采用 pointerdown+pointerup 坐标双重检验
if (!("closedBy" in HTMLDialogElement.prototype)) {
  const isOutsideDialog = (ev, dlg) => {
    const r = dlg.getBoundingClientRect();
    return ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom;
  };
  for (const dlg of document.querySelectorAll('dialog[closedby="any"]')) {
    let pressedOutside = false;
    dlg.addEventListener("pointerdown", (ev) => { pressedOutside = isOutsideDialog(ev, dlg); });
    dlg.addEventListener("pointerup", (ev) => {
      if (pressedOutside && isOutsideDialog(ev, dlg)) dlg.close();
      pressedOutside = false;
    });
  }
}

bootstrap();
