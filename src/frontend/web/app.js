import { applyGlobalTheme } from "/themes.js";

const THEME_STORAGE_KEY = "phm.theme.v1";
const LAN_STORAGE_KEY = "phm.lan.v1";
const DEVICE_STORAGE_KEY = "phm.device.v1";
const DRAFT_META_STORAGE_KEY = "phm.composer.draft.meta.v1";
const DRAFT_IDB_NAME = "centripump_phm_drafts";
const DRAFT_IDB_STORE = "drafts";
const DRAFT_IDB_KEY = "active";
const FIXED_LAN_PORT = 8765;

const ALERT_LABELS = {
  DANGER: "高危",
  NOTICE: "注意",
  NONE: "正常",
  RUNNING: "分析中",
  PENDING: "排队中",
  FAILED: "异常",
};

const FAILURE_LABELS = {
  NORMAL: "正常",
  BEARING_DEGRADATION: "轴承退化",
  CAVITATION: "吸入汽蚀",
  MOTOR_OVERLOAD: "电机过载",
  SEAL_LEAK: "机封渗漏",
  HYDRAULIC_IMBALANCE: "水力失衡",
  INSUFFICIENT_EVIDENCE: "证据不足",
  QA_DIRECT: "规程直答",
  UNKNOWN: "待归因",
};

const SOURCE_LABELS = {
  SCADA_MONITOR: "系统报警",
  MANUAL_SAFETY: "人工上报",
  SUPERVISORY_SYSTEM: "外部系统",
};

const FRESHNESS_LABELS = {
  ONLINE: { text: "在线", dot: "online" },
  DELAYED: { text: "延迟", dot: "warn" },
  SILENT: { text: "无流", dot: "" },
  NO_DATA: { text: "待接入", dot: "" },
};

function makeClientId() {
  if (typeof crypto !== "undefined" && crypto.randomUUID) return crypto.randomUUID();
  return `cid-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
}

/* ---------------- 1. 主题、局域网解析、配对码识别与鉴权 ---------------- */
function loadSavedTheme() {
  try {
    const parsed = JSON.parse(localStorage.getItem(THEME_STORAGE_KEY) || "{}");
    const mode = ["light", "dark", "system"].includes(parsed.mode) ? parsed.mode : "light";
    return { mode };
  } catch {
    return { mode: "light" };
  }
}

function loadSavedLan() {
  try {
    const parsed = JSON.parse(localStorage.getItem(LAN_STORAGE_KEY) || "{}");
    return {
      key: typeof parsed.key === "string" ? parsed.key : "",
      lastOrigin: typeof parsed.lastOrigin === "string" ? parsed.lastOrigin : "",
    };
  } catch {
    return { key: "", lastOrigin: "" };
  }
}

const themeState = loadSavedTheme();
applyGlobalTheme(themeState.mode);
const lanState = loadSavedLan();
let resolvedBaseUrl = "";
let serverLanUrl = "";
let isAuthenticated = false;

function persistTheme() {
  try { localStorage.setItem(THEME_STORAGE_KEY, JSON.stringify(themeState)); } catch { /* ignore */ }
}

function persistLan() {
  try { localStorage.setItem(LAN_STORAGE_KEY, JSON.stringify(lanState)); } catch { /* ignore */ }
}

function normalizeOriginInput(raw) {
  let s = String(raw || "").trim();
  if (!s) return "";
  if (!/^https?:\/\//i.test(s)) s = `http://${s}`;
  try {
    const u = new URL(s);
    const port = u.port || String(FIXED_LAN_PORT);
    return `${u.protocol}//${u.hostname}:${port}`;
  } catch {
    return "";
  }
}

function parsePairingPayload(raw) {
  const txt = String(raw || "").trim();
  if (!txt) return { origin: "", key: "", hasExplicitKey: false };
  if (/^centripump:\/\//i.test(txt)) {
    try {
      const u = new URL(txt);
      const k = (u.searchParams.get("k") || "").trim();
      return {
        origin: normalizeOriginInput(u.searchParams.get("o") || ""),
        key: k,
        hasExplicitKey: Boolean(k),
      };
    } catch { /* fallthrough */ }
  }
  if (/^https?:\/\//i.test(txt)) {
    try {
      const u = new URL(txt);
      const hashParams = new URLSearchParams((u.hash || "").replace(/^#/, ""));
      const key = (hashParams.get("k") || u.searchParams.get("k") || "").trim();
      const origin = `${u.protocol}//${u.hostname}:${u.port || FIXED_LAN_PORT}`;
      return { origin, key, hasExplicitKey: Boolean(key) };
    } catch { /* fallthrough */ }
  }
  return { origin: "", key: txt, hasExplicitKey: false };
}

function classifyQrPayload(rawText) {
  const txt = String(rawText || "").trim();
  if (!txt) return { kind: "other", label: "无效码", origin: "", key: "" };
  if (/\/api\/lan\/apk(?:[?#]|$)/i.test(txt)) {
    return { kind: "apk", label: "安装包码", origin: "", key: "" };
  }
  const parsed = parsePairingPayload(txt);
  const isBareKey = Boolean(parsed.key && !/^[a-z]+:\/\//i.test(txt) && !/\s/.test(txt) && parsed.key.length >= 8);
  if (parsed.key && (parsed.hasExplicitKey || isBareKey)) {
    return { kind: "pair", label: "配对码", origin: parsed.origin, key: parsed.key };
  }
  return { kind: "other", label: "非配对码", origin: parsed.origin, key: "" };
}

function consumeHashPairingKey() {
  const hash = window.location.hash || "";
  if (!hash.startsWith("#")) return;
  const params = new URLSearchParams(hash.slice(1));
  const pairedKey = (params.get("k") || "").trim();
  const pairedOrigin = normalizeOriginInput(params.get("o") || "");
  if (pairedOrigin) {
    lanState.lastOrigin = pairedOrigin;
    resolvedBaseUrl = pairedOrigin;
  }
  if (pairedKey) {
    lanState.key = pairedKey;
    persistLan();
    history.replaceState(null, "", window.location.pathname + window.location.search);
  }
}
consumeHashPairingKey();

const isNativeAndroid = () => Boolean(window.CentriPumpNative?.isAndroidShell?.());

function getDeviceHeaderId() {
  let baseId = "";
  try {
    baseId = localStorage.getItem(DEVICE_STORAGE_KEY) || "";
    if (!baseId) {
      baseId = `dev-${makeClientId().slice(0, 12)}`;
      localStorage.setItem(DEVICE_STORAGE_KEY, baseId);
    }
  } catch {
    baseId = "dev-ephemeral";
  }
  return isNativeAndroid() && !baseId.endsWith("-apk") ? `${baseId}-apk` : baseId;
}

async function fetchWithTimeout(url, options = {}, timeoutMs = 1500) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: ctrl.signal });
  } finally {
    clearTimeout(timer);
  }
}

async function probeOrigin(origin, timeoutMs = 450) {
  if (!origin || !origin.startsWith("http")) return false;
  try {
    const res = await fetchWithTimeout(`${origin}/api/lan/ping`, { method: "GET" }, timeoutMs);
    if (!res.ok) return false;
    const data = await res.json();
    return Boolean(data && data.service === "centripump-phm");
  } catch {
    return false;
  }
}

async function discoverSingleSubnetOrigin() {
  if (isNativeAndroid()) {
    const emuOrigin = `http://10.0.2.2:${FIXED_LAN_PORT}`;
    if (await probeOrigin(emuOrigin, 350)) return emuOrigin;
  }
  let nativePrefix = "";
  if (isNativeAndroid() && typeof window.CentriPumpNative.getDeviceSubnetPrefix === "function") {
    try { nativePrefix = String(window.CentriPumpNative.getDeviceSubnetPrefix() || "").trim(); } catch { nativePrefix = ""; }
  }
  if (!nativePrefix && lanState.lastOrigin) {
    try {
      const m = /^(\d{1,3}\.\d{1,3}\.\d{1,3})\.\d{1,3}$/.exec(new URL(lanState.lastOrigin).hostname);
      if (m) nativePrefix = m[1];
    } catch { /* ignore */ }
  }
  if (!nativePrefix) return "";
  const hosts = Array.from({ length: 254 }, (_, i) => `http://${nativePrefix}.${i + 1}:${FIXED_LAN_PORT}`);
  for (let offset = 0; offset < hosts.length; offset += 48) {
    const slice = hosts.slice(offset, offset + 48);
    const found = await Promise.all(slice.map(async (c) => ((await probeOrigin(c, 280)) ? c : "")));
    const hit = found.find(Boolean);
    if (hit) return hit;
  }
  return "";
}

async function resolveLanBaseUrl(candidateKey = "", explicitOrigin = "") {
  const normExplicit = normalizeOriginInput(explicitOrigin);
  if (normExplicit) {
    resolvedBaseUrl = normExplicit;
    lanState.lastOrigin = normExplicit;
    persistLan();
    return normExplicit;
  }
  if (resolvedBaseUrl) return resolvedBaseUrl;

  const currentOrigin = window.location.origin;
  if (!isNativeAndroid() && currentOrigin.startsWith("http") && (await probeOrigin(currentOrigin, 800))) {
    resolvedBaseUrl = "";
    lanState.lastOrigin = currentOrigin;
    persistLan();
    return "";
  }
  const discoveryKey = (candidateKey || lanState.key || "").trim();
  if (isNativeAndroid() && discoveryKey && typeof window.CentriPumpNative.discoverLanServer === "function") {
    try {
      const udpOrigin = String(window.CentriPumpNative.discoverLanServer(discoveryKey) || "").trim();
      if (udpOrigin.startsWith("http")) {
        resolvedBaseUrl = udpOrigin;
        lanState.lastOrigin = udpOrigin;
        persistLan();
        return resolvedBaseUrl;
      }
    } catch { /* fallback */ }
  }
  if (lanState.lastOrigin && (await probeOrigin(lanState.lastOrigin, 800))) {
    resolvedBaseUrl = lanState.lastOrigin;
    return resolvedBaseUrl;
  }
  const discovered = await discoverSingleSubnetOrigin();
  if (discovered) {
    resolvedBaseUrl = discovered;
    lanState.lastOrigin = discovered;
    persistLan();
    return resolvedBaseUrl;
  }
  return "";
}

async function apiFetch(path, options = {}) {
  const base = await resolveLanBaseUrl();
  if (isNativeAndroid() && !base) {
    throw new Error("NO_LAN_SERVER");
  }
  const headers = new Headers(options.headers || {});
  if (lanState.key) headers.set("X-PHM-Key", lanState.key);
  headers.set("X-PHM-Device", getDeviceHeaderId());
  const res = await fetch(`${base}${path}`, { ...options, headers, credentials: "include" });
  if (res.status === 401) {
    isAuthenticated = false;
    syncHeader();
    promptAuthDialog("密钥无效");
  }
  return res;
}

/* ---------------- 2. DOM 引用与状态 ---------------- */
const el = (tag, cls, txt) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (txt !== undefined && txt !== null) node.textContent = String(txt);
  return node;
};

const appState = {
  activeView: "assistant",
  archives: [],
  historyFilter: "ALL",
  historyQuery: "",
  currentTraceId: "",
  activeArchive: null,
  sending: false,
  pendingImages: [],
  pendingFiles: [],
  pendingRestoredDeviceId: "",
  inFlightSubmit: null,
  draftRevision: 0,
  shownDangerTurns: new Set(),

  includeResolved: false,
  alerts: { critical_count: 0, warning_count: 0, active_total: 0, held_count: 0, items: [] },
  woDrafts: {},

  devices: [],
  selectedDeviceId: "",
  userPickedDevice: false,
  channelSchemas: [],
  channelGroup: "all",
  defaultWindowMinutes: 15,
  dataSourceMode: "REAL",
  activeMetricsKey: "",
  manualIndex: [],
  manualChapter: 1,
  manualCache: new Map(),
};
const chartStates = new Map();
const imageObjectUrlCache = new Map();
let scadaStreamController = null;
let activeChatStreamController = null;
let activeElapsedTimer = null;
let pollTimer = null;
let chatPollTimer = null;
let qrStream = null;
let qrRafTimer = null;
let qrLockState = { text: "", streak: 0, frozen: false };

const topBarTitle = document.getElementById("top-bar-title");
const topBarSource = document.getElementById("top-bar-source");
const historyOpenBtn = document.getElementById("history-drawer-open");
const newChatBtn = document.getElementById("new-chat-btn");
const openSettingsBtn = document.getElementById("open-settings-btn");

const panes = {
  assistant: document.getElementById("pane-assistant"),
  tickets: document.getElementById("pane-tickets"),
  devices: document.getElementById("pane-devices"),
};
const navButtons = Array.from(document.querySelectorAll(".nav-tab[data-nav]"));
const navTicketsBadge = document.getElementById("nav-tickets-badge");

const chatStream = document.getElementById("chat-stream");
const chatWelcome = document.getElementById("chat-welcome");
const chatMessages = document.getElementById("chat-messages");
const chatDevicePill = document.getElementById("chat-device-pill");
const chatDeviceLabel = document.getElementById("chat-device-label");
const chatDeviceSelect = document.getElementById("chat-device-select");
const chatLookbackWrap = document.getElementById("chat-lookback-wrap");
const chatLookbackLabel = document.getElementById("chat-lookback-label");
const chatLookbackSelect = document.getElementById("chat-lookback");
const chatWoBtn = document.getElementById("chat-wo-btn");
const chatAttachStrip = document.getElementById("chat-attachment-strip");
const chatForm = document.getElementById("chat-form");
const chatFileInput = document.getElementById("chat-file-input");
const chatUploadBtn = document.getElementById("chat-upload-btn");
const chatInput = document.getElementById("chat-input");
const chatSendBtn = document.getElementById("chat-send-btn");
const chatError = document.getElementById("chat-error");
const chatErrorText = document.getElementById("chat-error-text");
const chatErrorCloseBtn = document.getElementById("chat-error-close");

const historyDrawer = document.getElementById("history-drawer");
const historyScroller = historyDrawer.querySelector(".Drawer-scroller");
const historySheet = historyDrawer.querySelector(".Drawer-sheet");
const historyCloseBtn = document.getElementById("history-drawer-close");
const drawerNewChatBtn = document.getElementById("drawer-new-chat-btn");
const historySearchInput = document.getElementById("history-search-input");
const historyFiltersEl = document.getElementById("history-filters");
const historyListEl = document.getElementById("history-list");
const historyEmptyEl = document.getElementById("history-empty");

const ticketsStatusEl = document.getElementById("mobile-tickets-status");
const toggleResolvedBtn = document.getElementById("mobile-toggle-resolved-btn");
const openReportBtn = document.getElementById("mobile-open-report-btn");
const ticketsListEl = document.getElementById("mobile-tickets-list");
const ticketsEmptyEl = document.getElementById("mobile-tickets-empty");

const mobileDeviceDot = document.getElementById("mobile-device-dot");
const mobileDeviceSelect = document.getElementById("mobile-device-select");
const mobileDeviceReadout = document.getElementById("mobile-device-readout");
const mobileDeviceWoBtn = document.getElementById("mobile-device-wo-btn");
const mobileChartsResetBtn = document.getElementById("mobile-charts-reset-btn");
const mobileChannelFilters = document.getElementById("mobile-channel-filters");
const mobileChartsGrid = document.getElementById("mobile-charts-grid");
const mobileKnownDevices = document.getElementById("mobile-known-devices");
const mobileChartContextMenu = document.getElementById("mobile-chart-context-menu");

const authDialog = document.getElementById("auth-dialog");
const closeAuthBtn = document.getElementById("close-auth-btn");
const authScanBtn = document.getElementById("auth-scan-btn");
const authForm = document.getElementById("auth-form");
const authOriginInput = document.getElementById("auth-origin-input");
const authKeyInput = document.getElementById("auth-key-input");
const authSubmitBtn = document.getElementById("auth-submit-btn");
const authErrorEl = document.getElementById("auth-error");

const qrScanDialog = document.getElementById("qr-scan-dialog");
const closeQrBtn = document.getElementById("close-qr-btn");
const qrStage = document.getElementById("qr-stage");
const qrVideo = document.getElementById("qr-video");
const qrFreezeCanvas = document.getElementById("qr-freeze-canvas");
const qrTargets = document.getElementById("qr-targets");
const qrCanvas = document.getElementById("qr-canvas");
const qrFileInput = document.getElementById("qr-file-input");
const qrRescanBtn = document.getElementById("qr-rescan-btn");
const qrFileBtn = document.getElementById("qr-file-btn");
const qrStatusEl = document.getElementById("qr-status");

const imagePreviewDialog = document.getElementById("image-preview-dialog");
const closeImagePreviewBtn = document.getElementById("close-image-preview-btn");
const imagePreviewImg = document.getElementById("image-preview-img");

const dangerDialog = document.getElementById("danger-alert-dialog");
const dangerBody = document.getElementById("danger-alert-body");
const closeDangerBtn = document.getElementById("close-danger-dialog-btn");

const reportDialog = document.getElementById("mobile-report-dialog");
const closeReportBtn = document.getElementById("close-mrep-btn");
const reportForm = document.getElementById("mrep-form");
const repDeviceInput = document.getElementById("mrep-device");
const repSeverity = document.getElementById("mrep-severity");
const repReporter = document.getElementById("mrep-reporter");
const repTitleInput = document.getElementById("mrep-title-input");
const repDetailInput = document.getElementById("mrep-detail");
const repErrorEl = document.getElementById("mrep-error");

const mwoDialog = document.getElementById("mobile-workorder-dialog");
const closeMwoBtn = document.getElementById("close-mwo-dialog-btn");
const mwoForm = document.getElementById("mwo-form");
const mwoDevice = document.getElementById("mwo-device");
const mwoEngineer = document.getElementById("mwo-engineer");
const mwoType = document.getElementById("mwo-type");
const mwoStatus = document.getElementById("mwo-status");
const mwoFault = document.getElementById("mwo-fault");
const mwoActions = document.getElementById("mwo-actions");
const mwoParts = document.getElementById("mwo-parts");
const mwoTrace = document.getElementById("mwo-trace");
const mwoResultBar = document.getElementById("mwo-result-bar");
const mwoResultText = document.getElementById("mwo-result-text");
const mwoCopyIdBtn = document.getElementById("mwo-copy-id-btn");
const mwoErrorEl = document.getElementById("mwo-error");

const mcmDialog = document.getElementById("mobile-metrics-dialog");
const mcmTitle = document.getElementById("mcm-title");
const mcmRange = document.getElementById("mcm-range");
const mcmGrid = document.getElementById("mcm-grid");
const closeMcmBtn = document.getElementById("close-mcm-btn");

const settingsDialog = document.getElementById("settings-dialog");
const closeSettingsBtn = document.getElementById("close-settings-dialog-btn");
const appearanceBtns = Array.from(document.querySelectorAll("#appearance-modes button[data-appearance]"));
const healthKv = document.getElementById("health-kv");
const copyPairBtn = document.getElementById("copy-pair-btn");
const switchKeyBtn = document.getElementById("switch-key-btn");
const openManualBtn = document.getElementById("open-manual-btn");

const manualDialog = document.getElementById("manual-dialog");
const closeManualBtn = document.getElementById("close-manual-dialog-btn");
const manualSearchInput = document.getElementById("manual-search-input");
const manualChaptersEl = document.getElementById("manual-chapters");
const manualSearchHitsEl = document.getElementById("manual-search-hits");
const manualReaderEl = document.getElementById("manual-reader");

/* ---------------- 3. 左侧交互抽屉 ---------------- */
async function openHistoryDrawer() {
  if (authDialog.open) authDialog.close();
  if (!historyDrawer.open) historyDrawer.showModal();
  if (!CSS.supports("scroll-initial-target", "nearest")) {
    historyScroller.scrollTo({ left: historyScroller.offsetWidth, behavior: "instant" });
    await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  }
  historyScroller.scrollTo({ left: 0, behavior: "auto" });
  renderHistoryList();
}

function closeHistoryDrawer() {
  if (!historyDrawer.open) return;
  historyScroller.scrollTo({ left: historyScroller.offsetWidth, behavior: "auto" });
}

if (!CSS.supports("animation-timeline: scroll()")) {
  historyScroller.addEventListener("scroll", () => {
    const w = Math.max(1, historySheet.offsetWidth);
    const ratio = Math.max(0, Math.min(1, 1 - historyScroller.scrollLeft / w));
    historyDrawer.style.setProperty("--drawer-backdrop", String(ratio));
  });
}

const visibleThreshold = 1 / Math.max(320, window.innerWidth);
const drawerObserver = new IntersectionObserver(
  (entries) => {
    const entry = entries.at(-1);
    if (!entry) return;
    if (entry.intersectionRatio < visibleThreshold && historyDrawer.open) {
      historyDrawer.close();
      historyOpenBtn.setAttribute("aria-expanded", "false");
    }
    if (entry.intersectionRatio >= 0.99) {
      historyOpenBtn.setAttribute("aria-expanded", "true");
    }
  },
  { root: historyDrawer, threshold: [visibleThreshold, 0.99] }
);
drawerObserver.observe(historySheet);

historyOpenBtn.addEventListener("click", openHistoryDrawer);
historyCloseBtn.addEventListener("click", closeHistoryDrawer);
historyDrawer.addEventListener("click", (ev) => {
  if (!historySheet.contains(ev.target)) closeHistoryDrawer();
});
historyDrawer.addEventListener("cancel", (ev) => {
  if (ev.cancelable) {
    ev.preventDefault();
    closeHistoryDrawer();
  }
});

/* ---------------- 4. 导航与顶栏同步 ---------------- */
function syncHeader() {
  const inChat = appState.activeView === "assistant";
  historyOpenBtn.hidden = !inChat;
  newChatBtn.hidden = !inChat;
  if (appState.activeView === "assistant") {
    topBarTitle.textContent = appState.activeArchive?.summary?.headline || "助理";
  } else if (appState.activeView === "tickets") {
    topBarTitle.textContent = "工单";
  } else {
    topBarTitle.textContent = "设备";
  }
  topBarSource.textContent = !isAuthenticated
    ? "未连接"
    : appState.dataSourceMode === "SIMULATOR"
      ? "测试"
      : "真实";
  topBarSource.classList.toggle("is-connected", isAuthenticated);
}

topBarSource.addEventListener("click", () => {
  promptAuthDialog();
});

function switchView(name) {
  if (!panes[name]) return;
  appState.activeView = name;
  for (const [k, pane] of Object.entries(panes)) pane.hidden = k !== name;
  for (const btn of navButtons) btn.setAttribute("aria-current", btn.dataset.nav === name ? "page" : "false");
  syncHeader();
  if (name === "tickets") {
    refreshAlerts({ force: true });
  } else if (name === "devices") {
    if (!chartStates.size && appState.devices.length > 0) populateMobileDeviceSelectors();
    loadActiveDeviceSeriesAndStream();
  }
}

navButtons.forEach((btn) => btn.addEventListener("click", () => switchView(btn.dataset.nav)));

/* ---------------- 5. 助理对话、草稿持久化、异常回退与历史列表 ---------------- */
let draftPersistTimer = null;

function showChatError(msg) {
  const txt = String(msg || "").trim();
  if (chatErrorText) chatErrorText.textContent = txt;
  else chatError.textContent = txt;
  chatError.hidden = !txt;
}

function clearChatError() {
  if (chatErrorText) chatErrorText.textContent = "";
  else chatError.textContent = "";
  chatError.hidden = true;
}

if (chatErrorCloseBtn) {
  chatErrorCloseBtn.addEventListener("click", clearChatError);
}

function openDraftDb() {
  return new Promise((resolve, reject) => {
    if (typeof indexedDB === "undefined") {
      reject(new Error("NO_IDB"));
      return;
    }
    const req = indexedDB.open(DRAFT_IDB_NAME, 1);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(DRAFT_IDB_STORE)) {
        db.createObjectStore(DRAFT_IDB_STORE);
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error || new Error("IDB_OPEN_FAILED"));
  });
}

async function readDraftFromIdb() {
  try {
    const db = await openDraftDb();
    return await new Promise((resolve) => {
      const tx = db.transaction(DRAFT_IDB_STORE, "readonly");
      const req = tx.objectStore(DRAFT_IDB_STORE).get(DRAFT_IDB_KEY);
      req.onsuccess = () => resolve(req.result || null);
      req.onerror = () => resolve(null);
      tx.oncomplete = () => db.close();
    });
  } catch {
    return null;
  }
}

async function writeDraftToIdb(payload) {
  try {
    const db = await openDraftDb();
    await new Promise((resolve) => {
      const tx = db.transaction(DRAFT_IDB_STORE, "readwrite");
      tx.objectStore(DRAFT_IDB_STORE).put(payload, DRAFT_IDB_KEY);
      tx.oncomplete = () => { db.close(); resolve(); };
      tx.onerror = () => { db.close(); resolve(); };
    });
  } catch { /* ignore */ }
}

async function deleteDraftFromIdb() {
  try {
    const db = await openDraftDb();
    await new Promise((resolve) => {
      const tx = db.transaction(DRAFT_IDB_STORE, "readwrite");
      tx.objectStore(DRAFT_IDB_STORE).delete(DRAFT_IDB_KEY);
      tx.oncomplete = () => { db.close(); resolve(); };
      tx.onerror = () => { db.close(); resolve(); };
    });
  } catch { /* ignore */ }
}

function buildCurrentComposerDraftPayload() {
  return {
    text: chatInput.value || "",
    deviceId: chatDeviceSelect.value.trim() || appState.pendingRestoredDeviceId || "",
    lookback: chatLookbackSelect.value || "30",
    images: appState.pendingImages.slice(),
    files: appState.pendingFiles.slice(),
    updatedAt: Date.now(),
  };
}

function writeComposerDraftSyncAndAsync(payload) {
  const hasContent = Boolean(
    String(payload.text || "").trim()
    || (payload.images && payload.images.length > 0)
    || (payload.files && payload.files.length > 0)
  );
  if (!hasContent) {
    try { localStorage.removeItem(DRAFT_META_STORAGE_KEY); } catch { /* ignore */ }
    deleteDraftFromIdb();
    return;
  }
  try {
    localStorage.setItem(
      DRAFT_META_STORAGE_KEY,
      JSON.stringify({
        text: payload.text,
        deviceId: payload.deviceId,
        lookback: payload.lookback,
        updatedAt: payload.updatedAt,
      })
    );
  } catch { /* ignore */ }
  writeDraftToIdb(payload);
}

function persistComposerDraft({ immediate = false } = {}) {
  appState.draftRevision += 1;
  if (draftPersistTimer) {
    clearTimeout(draftPersistTimer);
    draftPersistTimer = null;
  }
  const payload = buildCurrentComposerDraftPayload();
  if (immediate) {
    writeComposerDraftSyncAndAsync(payload);
    return;
  }
  // 先写文本/设备元数据保证强杀进程不丢，图片与大附件略微防抖写 IDB
  const hasContent = Boolean(
    String(payload.text || "").trim()
    || payload.images.length > 0
    || payload.files.length > 0
  );
  if (!hasContent) {
    writeComposerDraftSyncAndAsync(payload);
    return;
  }
  try {
    localStorage.setItem(
      DRAFT_META_STORAGE_KEY,
      JSON.stringify({
        text: payload.text,
        deviceId: payload.deviceId,
        lookback: payload.lookback,
        updatedAt: payload.updatedAt,
      })
    );
  } catch { /* ignore */ }
  draftPersistTimer = setTimeout(() => {
    draftPersistTimer = null;
    writeComposerDraftSyncAndAsync(buildCurrentComposerDraftPayload());
  }, 150);
}

function clearPersistedDraftIfUnedited(expectedRev) {
  if (appState.draftRevision !== expectedRev) return;
  appState.pendingRestoredDeviceId = "";
  if (draftPersistTimer) {
    clearTimeout(draftPersistTimer);
    draftPersistTimer = null;
  }
  try { localStorage.removeItem(DRAFT_META_STORAGE_KEY); } catch { /* ignore */ }
  deleteDraftFromIdb();
}

async function restoreComposerDraft() {
  const startRev = appState.draftRevision;
  try {
    const rawMeta = localStorage.getItem(DRAFT_META_STORAGE_KEY);
    if (rawMeta) {
      const meta = JSON.parse(rawMeta);
      if (meta && typeof meta.text === "string" && meta.text && !chatInput.value) {
        chatInput.value = meta.text;
        autoResizeChatInput();
      }
      if (meta?.deviceId) appState.pendingRestoredDeviceId = String(meta.deviceId);
      if (meta?.lookback && Array.from(chatLookbackSelect.options).some((o) => o.value === String(meta.lookback))) {
        chatLookbackSelect.value = String(meta.lookback);
      }
      syncChatLookbackVisibility();
    }
  } catch { /* ignore */ }

  const rec = await readDraftFromIdb();
  if (!rec || appState.sending || appState.draftRevision !== startRev) return;
  if (typeof rec.text === "string" && rec.text && !chatInput.value) {
    chatInput.value = rec.text;
    autoResizeChatInput();
  }
  if (rec.deviceId) appState.pendingRestoredDeviceId = String(rec.deviceId);
  if (rec.lookback && Array.from(chatLookbackSelect.options).some((o) => o.value === String(rec.lookback))) {
    chatLookbackSelect.value = String(rec.lookback);
  }
  if (Array.isArray(rec.images) && rec.images.length > 0 && appState.pendingImages.length === 0) {
    appState.pendingImages = rec.images.filter((i) => i && i.data_url).slice(0, 4);
  }
  if (Array.isArray(rec.files) && rec.files.length > 0 && appState.pendingFiles.length === 0) {
    appState.pendingFiles = rec.files.filter((f) => f && f.name).slice(0, 5);
  }
  syncChatLookbackVisibility();
  renderPendingAttachments();
  if (appState.pendingRestoredDeviceId && Array.from(chatDeviceSelect.options).some((o) => o.value === appState.pendingRestoredDeviceId)) {
    chatDeviceSelect.value = appState.pendingRestoredDeviceId;
    appState.pendingRestoredDeviceId = "";
    syncChatLookbackVisibility();
  }
}

window.addEventListener("pagehide", () => {
  if (appState.inFlightSubmit && !appState.draftRevision) return;
  if (appState.inFlightSubmit && appState.draftRevision === appState.inFlightSubmit.submitDraftRev) {
    const s = appState.inFlightSubmit;
    writeComposerDraftSyncAndAsync({
      text: s.rawText || s.text,
      deviceId: s.devId,
      lookback: String(s.lookbackVal || 30),
      images: s.images,
      files: s.attachments,
      updatedAt: Date.now(),
    });
  } else {
    persistComposerDraft({ immediate: true });
  }
});

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "hidden") {
    if (appState.inFlightSubmit && appState.draftRevision === appState.inFlightSubmit.submitDraftRev) {
      const s = appState.inFlightSubmit;
      writeComposerDraftSyncAndAsync({
        text: s.rawText || s.text,
        deviceId: s.devId,
        lookback: String(s.lookbackVal || 30),
        images: s.images,
        files: s.attachments,
        updatedAt: Date.now(),
      });
    } else {
      persistComposerDraft({ immediate: true });
    }
  }
});

function syncChatLookbackVisibility() {
  const devVal = chatDeviceSelect.value.trim();
  const hasDev = Boolean(devVal);
  chatLookbackWrap.hidden = !hasDev;
  chatDevicePill.classList.toggle("is-active", hasDev);
  chatDeviceLabel.textContent = hasDev ? devVal : "设备";
  const selectedOpt = chatLookbackSelect.options[chatLookbackSelect.selectedIndex];
  chatLookbackLabel.textContent = selectedOpt ? selectedOpt.textContent : "30分钟以内";
}
chatDeviceSelect.addEventListener("change", () => {
  appState.pendingRestoredDeviceId = "";
  syncChatLookbackVisibility();
  persistComposerDraft({ immediate: true });
});
chatLookbackSelect.addEventListener("change", () => {
  syncChatLookbackVisibility();
  persistComposerDraft({ immediate: true });
});

function stopActiveChatStream() {
  if (activeChatStreamController) {
    activeChatStreamController.abort();
    activeChatStreamController = null;
  }
  if (activeElapsedTimer) {
    clearInterval(activeElapsedTimer);
    activeElapsedTimer = null;
  }
  if (chatPollTimer) {
    clearTimeout(chatPollTimer);
    chatPollTimer = null;
  }
}

function startNewChat(prefillDevice = "", prefillPrompt = "") {
  stopActiveChatStream();
  appState.sending = false;
  appState.inFlightSubmit = null;
  chatSendBtn.disabled = false;
  clearChatError();
  appState.currentTraceId = "";
  appState.activeArchive = null;
  renderPendingAttachments();
  chatMessages.replaceChildren();
  chatMessages.hidden = true;
  chatWelcome.hidden = false;
  chatWoBtn.hidden = true;
  if (prefillDevice) {
    chatDeviceSelect.value = prefillDevice;
    chatLookbackSelect.value = "30";
  }
  syncChatLookbackVisibility();
  if (prefillPrompt) {
    chatInput.value = prefillPrompt;
    autoResizeChatInput();
    persistComposerDraft({ immediate: true });
  }
  syncHeader();
  renderHistoryList();
  closeHistoryDrawer();
  switchView("assistant");
  chatInput.focus();
}

newChatBtn.addEventListener("click", () => startNewChat());
drawerNewChatBtn.addEventListener("click", () => startNewChat());

function autoResizeChatInput() {
  chatInput.style.height = "auto";
  const next = Math.min(132, Math.max(36, chatInput.scrollHeight));
  chatInput.style.height = `${next}px`;
  chatInput.style.overflowY = chatInput.scrollHeight > 132 ? "auto" : "hidden";
}
chatInput.addEventListener("input", () => {
  autoResizeChatInput();
  clearChatError();
  persistComposerDraft();
});

chatInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    if (event.isComposing || event.keyCode === 229) return;
    chatForm.requestSubmit();
  }
});

function compressImageToDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const img = new Image();
      img.onload = () => {
        const scale = Math.min(1, 1280 / Math.max(img.width, img.height));
        const canvas = document.createElement("canvas");
        canvas.width = Math.max(1, Math.round(img.width * scale));
        canvas.height = Math.max(1, Math.round(img.height * scale));
        canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
        resolve(canvas.toDataURL("image/jpeg", 0.84));
      };
      img.onerror = reject;
      img.src = String(reader.result || "");
    };
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

function readTextFileSlice(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || "").slice(0, 30000));
    reader.onerror = reject;
    reader.readAsText(file.slice(0, 64 * 1024), "utf-8");
  });
}

chatUploadBtn.addEventListener("click", () => chatFileInput.click());

chatFileInput.addEventListener("change", async () => {
  const files = Array.from(chatFileInput.files || []);
  chatFileInput.value = "";
  clearChatError();
  for (const file of files) {
    if (file.type.startsWith("image/") || /\.(png|jpe?g|webp)$/i.test(file.name)) {
      if (appState.pendingImages.length >= 4) {
        showChatError("最多 4 张图片");
        continue;
      }
      try {
        const dataUrl = await compressImageToDataUrl(file);
        appState.pendingImages.push({ name: file.name || "photo.jpg", data_url: dataUrl });
      } catch {
        showChatError(`无法读取 ${file.name}`);
      }
    } else {
      if (appState.pendingFiles.length >= 5) {
        showChatError("最多 5 个文件");
        continue;
      }
      try {
        const text = await readTextFileSlice(file);
        appState.pendingFiles.push({
          name: file.name || "file.txt",
          mime_type: file.type || "text/plain",
          content_text: text,
          size_bytes: file.size || text.length,
        });
      } catch {
        appState.pendingFiles.push({
          name: file.name || "file.dat",
          mime_type: file.type || "application/octet-stream",
          content_text: "",
          size_bytes: file.size || 0,
        });
      }
    }
  }
  renderPendingAttachments();
  persistComposerDraft({ immediate: true });
});

function renderPendingAttachments() {
  const hasAny = appState.pendingImages.length > 0 || appState.pendingFiles.length > 0;
  chatAttachStrip.hidden = !hasAny;
  if (!hasAny) {
    chatAttachStrip.replaceChildren();
    return;
  }
  const pills = [];
  appState.pendingImages.forEach((img, idx) => {
    const pill = el("div", "pending-file-pill");
    const thumb = document.createElement("img");
    thumb.src = img.data_url;
    thumb.alt = img.name;
    const rm = el("button", "pending-file-remove", "×");
    rm.type = "button";
    rm.ariaLabel = `移除 ${img.name}`;
    rm.addEventListener("click", () => {
      appState.pendingImages.splice(idx, 1);
      renderPendingAttachments();
      persistComposerDraft({ immediate: true });
    });
    pill.append(thumb, el("span", "", img.name), rm);
    pills.push(pill);
  });
  appState.pendingFiles.forEach((f, idx) => {
    const pill = el("div", "pending-file-pill");
    const sizeKb = Math.max(1, Math.round((f.size_bytes || 0) / 1024));
    const rm = el("button", "pending-file-remove", "×");
    rm.type = "button";
    rm.ariaLabel = `移除 ${f.name}`;
    rm.addEventListener("click", () => {
      appState.pendingFiles.splice(idx, 1);
      renderPendingAttachments();
      persistComposerDraft({ immediate: true });
    });
    pill.append(el("span", "num", `${f.name} (${sizeKb}KB)`), rm);
    pills.push(pill);
  });
  chatAttachStrip.replaceChildren(...pills);
}

function splitPromptAndAttachments(rawInput) {
  const text = String(rawInput || "");
  const lines = text.split("\n");
  const cleanLines = [];
  const fileChips = [];
  for (const ln of lines) {
    const m = /^\[附件\s+(.+?)\]$/.exec(ln.trim());
    if (m) { fileChips.push(m[1]); break; }
    cleanLines.push(ln);
  }
  for (const ln of lines) {
    const m = /^\[附件\s+(.+?)\]$/.exec(ln.trim());
    if (m && !fileChips.includes(m[1])) fileChips.push(m[1]);
  }
  return {
    prompt: cleanLines.join("\n").trim() || (fileChips.length > 0 ? "已上传文件" : ""),
    fileChips,
  };
}

function openImagePreview(src) {
  if (!src) return;
  imagePreviewImg.src = src;
  if (!imagePreviewDialog.open) imagePreviewDialog.showModal();
}
closeImagePreviewBtn.addEventListener("click", () => imagePreviewDialog.close());

async function loadAuthImageInto(imgEl, traceId, imageId) {
  const cacheKey = `${traceId}/${imageId}`;
  const cached = imageObjectUrlCache.get(cacheKey);
  if (cached) {
    imgEl.src = cached;
    return;
  }
  try {
    const res = await apiFetch(`/api/archives/${encodeURIComponent(traceId)}/images/${encodeURIComponent(imageId)}`);
    if (!res.ok) return;
    const blob = await res.blob();
    const objUrl = URL.createObjectURL(blob);
    imageObjectUrlCache.set(cacheKey, objUrl);
    if (imgEl.isConnected) imgEl.src = objUrl;
  } catch { /* ignore */ }
}

function buildUserImageGrid(traceId, imageIds = [], localDataUrls = []) {
  const count = localDataUrls.length > 0 ? localDataUrls.length : imageIds.length;
  if (!count) return null;
  const grid = el("div", "msg-image-grid");
  for (let idx = 0; idx < count; idx += 1) {
    const btn = el("button", "msg-image-thumb-btn");
    btn.type = "button";
    btn.ariaLabel = "查看大图";
    const img = document.createElement("img");
    img.className = "msg-image-thumb";
    img.alt = "现场图片";
    if (localDataUrls[idx]) {
      img.src = localDataUrls[idx];
    } else if (traceId && imageIds[idx]) {
      loadAuthImageInto(img, traceId, imageIds[idx]);
    }
    btn.addEventListener("click", () => openImagePreview(img.currentSrc || img.src));
    btn.appendChild(img);
    grid.appendChild(btn);
  }
  return grid;
}

function buildUserMessageRow({ prompt, fileChips = [], traceId = "", imageIds = [], localDataUrls = [] }) {
  const userRow = el("div", "msg-row is-user");
  const bubble = el("div", "msg-user-bubble");
  const imgGrid = buildUserImageGrid(traceId, imageIds, localDataUrls);
  if (imgGrid) bubble.appendChild(imgGrid);
  if (prompt) bubble.appendChild(el("div", "", prompt));
  if (fileChips.length > 0) {
    const attRow = el("div", "msg-attach-row");
    fileChips.forEach((c) => attRow.appendChild(el("span", "msg-attach-chip num", c)));
    bubble.appendChild(attRow);
  }
  userRow.appendChild(bubble);
  return userRow;
}

function formatDurationBadge(ms) {
  const val = Number(ms || 0);
  if (!Number.isFinite(val) || val <= 0) return "";
  return val >= 1000 ? `${(val / 1000).toFixed(1)}s` : `${val}ms`;
}

function populateProcessStepsList(listEl, steps) {
  listEl.replaceChildren(
    ...(steps || []).map((step) => {
      const cls = step.status === "running"
        ? "process-step is-running"
        : step.status === "done"
          ? "process-step is-done"
          : "process-step";
      const li = el("li", cls);
      li.append(
        el("span", "process-dot"),
        el("span", "process-step-name", step.label || step.node),
        el("span", "process-step-detail", step.detail || ""),
        el("span", "process-step-time num", formatDurationBadge(step.elapsed_ms))
      );
      return li;
    })
  );
}

function buildProcessBox(steps, { isLive = false, elapsedMs = 0 } = {}) {
  const box = el("details", "process-box");
  box.open = Boolean(isLive);
  const summary = el("summary", "process-summary");
  if (isLive) {
    const a11yProg = document.createElement("progress");
    a11yProg.className = "visually-hidden";
    a11yProg.setAttribute("aria-label", "分析中");
    const spinner = el("span", "loading-spinner");
    spinner.setAttribute("aria-hidden", "true");
    summary.append(a11yProg, spinner);
  }
  const activeStep = (steps || []).find((s) => s.status === "running");
  const doneCnt = (steps || []).filter((s) => s.status === "done").length;
  const labelText = isLive
    ? `${activeStep ? `${activeStep.label}中` : "处理中"}…`
    : `过程 · ${doneCnt} 步`;
  summary.appendChild(el("span", "process-status-label", labelText));
  const elapsedSpan = el("span", "process-elapsed num", isLive ? `${(elapsedMs / 1000).toFixed(1)}s` : formatDurationBadge(elapsedMs));
  summary.appendChild(elapsedSpan);
  box.appendChild(summary);

  const listEl = el("ol", "process-steps");
  populateProcessStepsList(listEl, steps);
  box.appendChild(listEl);
  return { box, labelEl: summary.querySelector(".process-status-label"), elapsedEl: elapsedSpan, listEl };
}

function buildLiveAssistantCard(steps, startMono) {
  const row = el("div", "msg-row");
  const card = el("div", "msg-assistant-card");
  const proc = buildProcessBox(steps, { isLive: true, elapsedMs: Date.now() - startMono });
  const body = el("div", "msg-assistant-body");
  card.append(proc.box, body);
  row.appendChild(card);
  return { row, card, proc, body, startMono };
}

const LOGIC_KIND_LABELS = {
  OBSERVATION: "现象",
  INFERENCE: "机理",
  ACTION: "措施",
};

function buildHighlightedTextFragment(fullText, quoteSpan) {
  const frag = document.createDocumentFragment();
  const txt = String(fullText || "");
  const q = String(quoteSpan || "").trim();
  if (!q || q.length < 2) {
    frag.appendChild(document.createTextNode(txt));
    return frag;
  }
  const pos = txt.indexOf(q);
  if (pos < 0) {
    frag.appendChild(document.createTextNode(txt));
    if (txt && q !== txt) {
      const sub = el("div", "binding-quote-sub", `摘录：「${q}」`);
      frag.appendChild(sub);
    }
    return frag;
  }
  if (pos > 0) frag.appendChild(document.createTextNode(txt.slice(0, pos)));
  frag.appendChild(el("mark", "binding-quote-mark", q));
  if (pos + q.length < txt.length) {
    frag.appendChild(document.createTextNode(txt.slice(pos + q.length)));
  }
  return frag;
}

function resolveBindingGroundTruth(binding, st) {
  const sid = String(binding?.source_id || "").trim();
  const label = String(binding?.target_label || sid || "依据").trim();
  const quote = String(binding?.quote_span || "").trim();
  let text = "";
  let meta = "";
  let imageId = "";

  if (sid.startsWith("manual:")) {
    const rawId = sid.slice(7);
    const ev = (st?.manual?.evidences || []).find((e) => `${e.doc_id}#${e.chunk_id}` === rawId);
    if (ev) {
      text = `${ev.section ? `【${ev.section}】` : ""}${ev.quote || ""}`.trim();
      meta = ev.locator || "";
    }
  } else if (sid.startsWith("metric:")) {
    const rest = sid.slice(7);
    const lastColon = rest.lastIndexOf(":");
    if (lastColon > 0) {
      const seg = rest.slice(0, lastColon);
      const mName = rest.slice(lastColon + 1);
      const m = (st?.data?.measurements || []).find((item) => item.segment === seg && item.name === mName);
      if (m) {
        const unitTxt = m.unit && m.unit !== "count" ? ` ${m.unit}` : "";
        const winTxt = m.start_time && m.end_time
          ? `（${String(m.start_time).slice(11, 19)} ~ ${String(m.end_time).slice(11, 19)}）`
          : "";
        text = `${label}：${m.value}${unitTxt}${winTxt}`;
      }
    }
  } else if (sid.startsWith("segment:")) {
    const segIdx = Number(sid.slice(8));
    const seg = (st?.data?.segments || []).find((s) => Number(s.index) === segIdx);
    if (seg) {
      const hits = Array.isArray(seg.rule_hits) && seg.rule_hits.length ? ` · 规则 ${seg.rule_hits.join("、")}` : "";
      text = `分段 #${seg.index} [${seg.state}] ${String(seg.start_time || "").slice(11, 19)}~${String(seg.end_time || "").slice(11, 19)}（${seg.data_points} 点${hits}）`;
    }
  } else if (sid.startsWith("flag:")) {
    const code = sid.slice(5);
    text = quote && quote !== code ? `${code}：${quote}` : `触发项目/国标阈值判定规则 ${code}`;
  } else if (sid.startsWith("alarm:")) {
    const code = sid.slice(6);
    text = `现场报警码 ${code}`;
  } else if (sid.startsWith("vision:")) {
    const m = /^vision:(img-\d+)(?::(\d+))?$/.exec(sid);
    if (m) {
      imageId = m[1];
      const fIdx = m[2] !== undefined ? Number(m[2]) : null;
      if (fIdx !== null && st?.vision?.findings?.[fIdx]) {
        const f = st.vision.findings[fIdx];
        text = `[${f.image_id}] ${f.defect_type}（${f.severity}）@ ${f.location}：${f.evidence}`;
      }
    }
    if (!text && st?.vision?.summary) {
      text = st.vision.summary;
    }
  } else if (sid.startsWith("turn:")) {
    const m = /^turn:(\d+):(engineer|assistant)$/.exec(sid);
    if (m) {
      const tHit = (st?.session?.turns || []).find((item) => Number(item.turn_index) === Number(m[1]));
      if (tHit) {
        text = m[2] === "engineer" ? tHit.engineer_input : tHit.assistant_reply;
      }
    }
  } else if (sid.startsWith("step:")) {
    const stepId = sid.slice(5);
    const stepHit = (st?.session?.repair_steps || []).find((item) => item.step_id === stepId);
    if (stepHit) {
      text = `${stepHit.step_id}（${stepHit.completed ? "已完成" : "待执行"}）：${stepHit.instruction}`;
    }
  }

  if (!text) text = quote || label;
  return { label, text, quote, meta, imageId };
}

async function openTraceImageById(traceId, imageId) {
  const cacheKey = `${traceId}/${imageId}`;
  const cached = imageObjectUrlCache.get(cacheKey);
  if (cached) {
    openImagePreview(cached);
    return;
  }
  try {
    const res = await apiFetch(`/api/archives/${encodeURIComponent(traceId)}/images/${encodeURIComponent(imageId)}`);
    if (!res.ok) return;
    const blob = await res.blob();
    const objUrl = URL.createObjectURL(blob);
    imageObjectUrlCache.set(cacheKey, objUrl);
    openImagePreview(objUrl);
  } catch { /* ignore */ }
}

function buildLogicChainFold(logicChain, st, traceId) {
  const fold = el("details", "msg-fold");
  fold.appendChild(el("summary", "", `推理与依据 (${logicChain.length})`));
  const ul = el("ol", "logic-step-list");
  logicChain.forEach((node) => {
    const li = el("li", "logic-step-item");
    const line = el("div", "logic-step-main");
    const rawKind = String(node.kind || "OBSERVATION").toUpperCase();
    const kindLabel = LOGIC_KIND_LABELS[rawKind] || rawKind;
    line.append(
      el("span", `logic-kind-badge is-${rawKind.toLowerCase()}`, kindLabel),
      el("span", "logic-step-claim", node.claim || "")
    );
    li.appendChild(line);

    const bindings = Array.isArray(node.bindings) ? node.bindings : [];
    if (bindings.length > 0) {
      const chipRow = el("div", "logic-binding-row");
      const preview = el("div", "logic-binding-preview");
      preview.hidden = true;
      let activeIdx = -1;
      const chipBtns = [];

      bindings.forEach((b, bIdx) => {
        const resolved = resolveBindingGroundTruth(b, st);
        const chip = el("button", "logic-binding-chip", resolved.label);
        chip.type = "button";
        chip.setAttribute("aria-expanded", "false");
        chip.addEventListener("click", () => {
          if (activeIdx === bIdx && !preview.hidden) {
            activeIdx = -1;
            preview.hidden = true;
            chip.setAttribute("aria-expanded", "false");
            return;
          }
          activeIdx = bIdx;
          chipBtns.forEach((btn, idx) => btn.setAttribute("aria-expanded", String(idx === bIdx)));
          preview.replaceChildren();
          const pHead = el("div", "logic-binding-preview-head");
          pHead.appendChild(el("strong", "", resolved.label));
          if (resolved.meta) pHead.appendChild(el("span", "muted num", resolved.meta));
          const pBody = el("div", "logic-binding-preview-body");
          pBody.appendChild(buildHighlightedTextFragment(resolved.text, resolved.quote));
          preview.append(pHead, pBody);
          if (resolved.imageId && traceId) {
            const viewImgBtn = el("button", "chip btn-xs logic-binding-img-btn", "查看现场图");
            viewImgBtn.type = "button";
            viewImgBtn.addEventListener("click", () => openTraceImageById(traceId, resolved.imageId));
            preview.appendChild(viewImgBtn);
          }
          preview.hidden = false;
        });
        chipBtns.push(chip);
        chipRow.appendChild(chip);
      });

      li.append(chipRow, preview);
    }
    ul.appendChild(li);
  });
  fold.appendChild(ul);
  return fold;
}

function renderActiveArchiveThread() {
  const detail = appState.activeArchive;
  if (!detail) {
    chatMessages.hidden = true;
    chatWelcome.hidden = false;
    chatWoBtn.hidden = true;
    return;
  }
  const sum = detail.summary || {};
  const st = detail.state || {};
  const turns = st.session?.turns || [];
  const steps = st.session?.repair_steps || [];
  const traceId = sum.trace_id || st.context?.trace_id || "";
  const processSteps = detail.process_steps || [];

  chatWelcome.hidden = true;
  chatMessages.hidden = false;
  chatWoBtn.hidden = !sum.device_id || sum.device_id === "GENERAL-QA";

  const nodes = [];
  if (turns.length === 0) {
    const parsed = splitPromptAndAttachments(st.context?.user_query || sum.headline);
    const initialIds = (st.context?.image_refs || []).map((r) => r.image_id);
    nodes.push(buildUserMessageRow({
      prompt: parsed.prompt,
      fileChips: parsed.fileChips,
      traceId,
      imageIds: initialIds,
    }));
  }

  turns.forEach((turn, idx) => {
    const isLastTurn = idx === turns.length - 1;
    const parsed = splitPromptAndAttachments(turn.engineer_input || "");
    const turnImgIds = Array.isArray(turn.added_image_ids) ? turn.added_image_ids : [];
    nodes.push(buildUserMessageRow({
      prompt: parsed.prompt || (turnImgIds.length ? "" : "—"),
      fileChips: parsed.fileChips,
      traceId,
      imageIds: turnImgIds,
    }));

    const aiRow = el("div", "msg-row");
    const card = el("div", "msg-assistant-card");
    const head = el("div", "msg-assistant-head");
    const sev = isLastTurn ? sum.alert_severity : (turn.alert_severity || "NONE");
    const sevCls = sev === "DANGER" ? "tag-critical" : sev === "NOTICE" ? "tag-warning" : "tag-ok";
    const rawFm = isLastTurn ? sum.failure_mode : turn.failure_mode;
    const fmLabel = FAILURE_LABELS[rawFm] || rawFm || "结论";
    head.append(
      el("span", `tag-pill ${sevCls}`, `${ALERT_LABELS[sev] || "正常"} · ${fmLabel}`),
      el("span", "muted num", `#${turn.turn_index || idx + 1} ${turn.created_at ? String(turn.created_at).slice(11, 19) : ""}`)
    );
    card.appendChild(head);

    if (isLastTurn && processSteps.length > 0 && sum.status === "COMPLETED") {
      card.appendChild(buildProcessBox(processSteps, { isLive: false, elapsedMs: sum.elapsed_ms || 0 }).box);
    }

    card.appendChild(el("div", "msg-assistant-body", turn.assistant_reply || "—"));

    if (Array.isArray(turn.logic_chain) && turn.logic_chain.length > 0) {
      card.appendChild(buildLogicChainFold(turn.logic_chain, st, traceId));
    }

    if (isLastTurn && steps.length > 0) {
      const fold = el("details", "msg-fold");
      fold.open = true;
      const doneCnt = steps.filter((s) => s.completed).length;
      fold.appendChild(el("summary", "", `排查清单 (${doneCnt}/${steps.length})`));
      const ul = el("ul", "repair-step-list");
      steps.forEach((step) => {
        const li = document.createElement("li");
        const label = el("label", "repair-step-label");
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.checked = Boolean(step.completed);
        cb.dataset.stepId = step.step_id;
        cb.addEventListener("change", () => syncRepairSteps(sum.trace_id, ul));
        label.append(cb, el("span", "", step.instruction));
        li.appendChild(label);
        ul.appendChild(li);
      });
      fold.appendChild(ul);
      card.appendChild(fold);
    }

    aiRow.appendChild(card);
    nodes.push(aiRow);
  });

  if (sum.status === "RUNNING" || sum.status === "PENDING") {
    if (turns.length > 0 && detail.pending_turn) {
      const pParsed = splitPromptAndAttachments(detail.pending_turn.message || "");
      nodes.push(buildUserMessageRow({
        prompt: pParsed.prompt,
        fileChips: pParsed.fileChips,
        traceId,
        imageIds: detail.pending_turn.image_ids || [],
      }));
    }
    const defaultSteps = processSteps.length > 0
      ? processSteps
      : [
          { node: "engineer_text", label: "语义解析", status: "running", detail: "", elapsed_ms: 0 },
          { node: "manual", label: "规程检索", status: "pending", detail: "", elapsed_ms: 0 },
          { node: "reasoner", label: "综合归因", status: "pending", detail: "", elapsed_ms: 0 },
          { node: "assistant_reply", label: "生成答复", status: "pending", detail: "", elapsed_ms: 0 },
        ];
    const liveCard = buildLiveAssistantCard(defaultSteps, Date.now() - Number(sum.elapsed_ms || 0));
    nodes.push(liveCard.row);
  } else if (sum.status === "FAILED") {
    const failCard = el("div", "msg-assistant-card");
    failCard.append(el("span", "tag-pill tag-critical", "异常"), el("div", "msg-assistant-body", sum.error || "执行失败"));
    nodes.push(failCard);
  }

  chatMessages.replaceChildren(...nodes);
  chatStream.scrollTop = chatStream.scrollHeight;

  const alertDedupKey = `${sum.trace_id}-${st.alert?.alert_id || sum.turn_count}`;
  if (sum.popup_required && st.alert?.severity === "DANGER" && !appState.shownDangerTurns.has(alertDedupKey)) {
    appState.shownDangerTurns.add(alertDedupKey);
    openDangerAlert(st.alert);
  }
}

async function syncRepairSteps(traceId, ulEl) {
  const checked = Array.from(ulEl.querySelectorAll("input[type='checkbox']:checked")).map((cb) => cb.dataset.stepId);
  try {
    const res = await apiFetch(`/api/archives/${encodeURIComponent(traceId)}/steps`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ completed_step_ids: checked }),
    });
    if (res.ok) {
      appState.activeArchive = await res.json();
      renderActiveArchiveThread();
      fetchArchives();
    }
  } catch { /* ignore */ }
}

function openDangerAlert(alertObj) {
  const titleEl = document.getElementById("danger-alert-title");
  if (titleEl) titleEl.textContent = alertObj?.title || "紧急指标告警";
  const triggers = Array.isArray(alertObj?.hard_triggers) ? alertObj.hard_triggers.filter(Boolean) : [];
  const bodyNodes = [];
  if (triggers.length > 0) {
    const ul = el("ul", "repair-step-list");
    triggers.forEach((t) => ul.appendChild(el("li", "", t)));
    bodyNodes.push(ul);
  } else {
    bodyNodes.push(el("p", "", alertObj?.summary || alertObj?.title || "检出紧急越限指标"));
  }
  dangerBody.replaceChildren(...bodyNodes);
  if (!dangerDialog.open) dangerDialog.showModal();
}

async function openArchiveSession(traceId) {
  stopActiveChatStream();
  try {
    const res = await apiFetch(`/api/archives/${encodeURIComponent(traceId)}`);
    if (!res.ok) return;
    const detail = await res.json();
    appState.currentTraceId = traceId;
    appState.activeArchive = detail;
    if (detail.summary?.device_id && detail.summary.device_id !== "GENERAL-QA") {
      chatDeviceSelect.value = detail.summary.device_id;
    }
    syncChatLookbackVisibility();
    syncHeader();
    renderActiveArchiveThread();
    renderHistoryList();
    closeHistoryDrawer();
    switchView("assistant");
    if (detail.summary?.status === "RUNNING" || detail.summary?.status === "PENDING") {
      const liveCards = chatMessages.querySelectorAll(".msg-assistant-card");
      const lastCard = liveCards[liveCards.length - 1];
      const liveCard = lastCard
        ? {
            proc: {
              labelEl: lastCard.querySelector(".process-status-label"),
              elapsedEl: lastCard.querySelector(".process-elapsed"),
              listEl: lastCard.querySelector(".process-steps"),
            },
            body: lastCard.querySelector(".msg-assistant-body"),
            startMono: Date.now() - Number(detail.summary?.elapsed_ms || 0),
          }
        : null;
      connectArchiveStream(traceId, liveCard);
    }
  } catch { /* ignore */ }
}

function finishSubmitSuccess(detailPayload) {
  stopActiveChatStream();
  const snap = appState.inFlightSubmit;
  appState.inFlightSubmit = null;
  appState.sending = false;
  chatSendBtn.disabled = false;
  clearChatError();
  if (snap) {
    clearPersistedDraftIfUnedited(snap.submitDraftRev);
  }
  appState.activeArchive = detailPayload;
  syncHeader();
  renderActiveArchiveThread();
  fetchArchives();
}

function rollbackFailedSubmit(errorMessage) {
  stopActiveChatStream();
  const snap = appState.inFlightSubmit;
  appState.inFlightSubmit = null;
  appState.sending = false;
  chatSendBtn.disabled = false;

  if (snap) {
    try { snap.optUserRow?.remove(); } catch { /* ignore */ }
    try { snap.liveCard?.row?.remove(); } catch { /* ignore */ }
    appState.currentTraceId = snap.prevTraceId || "";
    appState.activeArchive = snap.prevArchive || null;

    if (snap.prevArchive) {
      renderActiveArchiveThread();
    } else {
      chatMessages.replaceChildren();
      chatMessages.hidden = true;
      chatWelcome.hidden = false;
      chatWoBtn.hidden = true;
    }

    if (appState.draftRevision === snap.submitDraftRev) {
      chatInput.value = snap.rawText ?? snap.text ?? "";
      autoResizeChatInput();
      appState.pendingImages = (snap.images || []).slice();
      appState.pendingFiles = (snap.attachments || []).slice();
      renderPendingAttachments();
      if (snap.devId && Array.from(chatDeviceSelect.options).some((o) => o.value === snap.devId)) {
        chatDeviceSelect.value = snap.devId;
      } else if (!snap.devId) {
        chatDeviceSelect.value = "";
      }
      if (snap.lookbackVal !== undefined && Array.from(chatLookbackSelect.options).some((o) => o.value === String(snap.lookbackVal))) {
        chatLookbackSelect.value = String(snap.lookbackVal);
      }
      syncChatLookbackVisibility();
      writeComposerDraftSyncAndAsync({
        text: chatInput.value,
        deviceId: chatDeviceSelect.value.trim(),
        lookback: chatLookbackSelect.value || "30",
        images: appState.pendingImages.slice(),
        files: appState.pendingFiles.slice(),
        updatedAt: Date.now(),
      });
    }
    syncHeader();
    renderHistoryList();
    fetchArchives();
  }

  showChatError(errorMessage || "请求执行失败，已恢复至发送前状态");
  chatInput.focus();
}

async function connectArchiveStream(traceId, liveCard = null) {
  if (activeChatStreamController) activeChatStreamController.abort();
  if (activeElapsedTimer) { clearInterval(activeElapsedTimer); activeElapsedTimer = null; }
  if (chatPollTimer) { clearTimeout(chatPollTimer); chatPollTimer = null; }

  const ctrl = new AbortController();
  activeChatStreamController = ctrl;
  const startMono = liveCard?.startMono || Date.now();
  if (liveCard?.proc?.elapsedEl) {
    activeElapsedTimer = setInterval(() => {
      if (!liveCard.proc.elapsedEl.isConnected) return;
      liveCard.proc.elapsedEl.textContent = `${((Date.now() - startMono) / 1000).toFixed(1)}s`;
    }, 100);
  }

  let finishedCleanly = false;
  try {
    const base = await resolveLanBaseUrl();
    const headers = new Headers();
    if (lanState.key) headers.set("X-PHM-Key", lanState.key);
    headers.set("X-PHM-Device", getDeviceHeaderId());
    const res = await fetch(`${base}/api/archives/${encodeURIComponent(traceId)}/stream`, {
      headers,
      credentials: "include",
      signal: ctrl.signal,
    });
    if (!res.ok || !res.body) throw new Error("STREAM_HTTP");

    const reader = res.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buf = "";
    while (!ctrl.signal.aborted && appState.currentTraceId === traceId) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const blocks = buf.split("\n\n");
      buf = blocks.pop() || "";
      for (const block of blocks) {
        const lines = block.split("\n");
        const evLine = lines.find((l) => l.startsWith("event: "));
        const dataLine = lines.find((l) => l.startsWith("data: "));
        if (!evLine || !dataLine) continue;
        const evType = evLine.slice(7).trim();
        let payload;
        try { payload = JSON.parse(dataLine.slice(6)); } catch { continue; }

        if (evType === "stage" && liveCard?.proc) {
          const steps = payload.steps || [];
          const activeStep = steps.find((s) => s.status === "running");
          if (liveCard.proc.labelEl) {
            liveCard.proc.labelEl.textContent = `${activeStep ? `${activeStep.label}中` : (payload.reply_ready ? "核验中" : "处理中")}…`;
          }
          if (liveCard.proc.listEl) populateProcessStepsList(liveCard.proc.listEl, steps);
          if (payload.urgent_alert?.popup_required && payload.urgent_alert?.severity === "DANGER") {
            const liveKey = `${traceId}-${payload.urgent_alert.alert_id || "live"}`;
            if (!appState.shownDangerTurns.has(liveKey)) {
              appState.shownDangerTurns.add(liveKey);
              openDangerAlert(payload.urgent_alert);
            }
          }
          if (chatStream.scrollHeight - chatStream.scrollTop - chatStream.clientHeight < 120) {
            chatStream.scrollTop = chatStream.scrollHeight;
          }
        } else if (evType === "delta" && liveCard?.body) {
          liveCard.body.classList.add("is-streaming");
          liveCard.body.textContent = payload.accumulated || "";
          if (liveCard.proc?.labelEl) liveCard.proc.labelEl.textContent = "生成答复中…";
          if (chatStream.scrollHeight - chatStream.scrollTop - chatStream.clientHeight < 140) {
            chatStream.scrollTop = chatStream.scrollHeight;
          }
        } else if (evType === "done") {
          finishedCleanly = true;
          finishSubmitSuccess(payload);
          return;
        } else if (evType === "error") {
          finishedCleanly = true;
          rollbackFailedSubmit(payload.error || "系统内部错误，请稍后重试");
          return;
        }
      }
    }
  } catch { /* fallback to polling below */ }

  if (!finishedCleanly && !ctrl.signal.aborted && appState.currentTraceId === traceId) {
    scheduleChatJobPoll({ trace_id: traceId, status: "RUNNING" }, 0);
  } else if (activeElapsedTimer) {
    clearInterval(activeElapsedTimer);
    activeElapsedTimer = null;
  }
}

function scheduleChatJobPoll(summary, errStreak = 0) {
  if (chatPollTimer) { clearTimeout(chatPollTimer); chatPollTimer = null; }
  if (!summary || (summary.status !== "RUNNING" && summary.status !== "PENDING")) return;
  const tid = summary.trace_id;
  chatPollTimer = setTimeout(async () => {
    if (appState.currentTraceId !== tid) return;
    try {
      const res = await apiFetch(`/api/archives/${encodeURIComponent(tid)}`);
      if (!res.ok) {
        if (errStreak >= 2 || res.status === 404 || res.status === 401) {
          rollbackFailedSubmit(res.status === 401 ? "访问密钥已失效，请重新连接" : "无法获取执行结果，已恢复至发送前状态");
          return;
        }
        scheduleChatJobPoll(summary, errStreak + 1);
        return;
      }
      const detail = await res.json();
      if (detail.summary?.status === "FAILED") {
        rollbackFailedSubmit(detail.summary.error || "系统执行失败，已恢复至发送前状态");
        return;
      }
      if (detail.summary?.status === "RUNNING" || detail.summary?.status === "PENDING") {
        appState.activeArchive = detail;
        renderActiveArchiveThread();
        fetchArchives();
        scheduleChatJobPoll(detail.summary, 0);
        return;
      }
      finishSubmitSuccess(detail);
    } catch {
      if (errStreak >= 2) {
        rollbackFailedSubmit("与服务端连接中断，已恢复至发送前状态");
      } else {
        scheduleChatJobPoll(summary, errStreak + 1);
      }
    }
  }, 1200);
}

chatForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  if (appState.sending) return;
  if (!isAuthenticated) {
    promptAuthDialog("请先连接");
    return;
  }
  const rawText = chatInput.value;
  const text = rawText.trim();
  if (!text && appState.pendingImages.length === 0 && appState.pendingFiles.length === 0) return;

  clearChatError();
  appState.sending = true;
  chatSendBtn.disabled = true;
  stopActiveChatStream();

  const images = appState.pendingImages.slice();
  const attachments = appState.pendingFiles.slice();
  const clientId = makeClientId();
  const existingTrace = appState.currentTraceId;
  const prevArchive = appState.activeArchive;
  const priorImgCount = existingTrace ? (appState.activeArchive?.state?.context?.image_refs?.length || 0) : 0;
  const devId = chatDeviceSelect.value.trim();
  const lookbackVal = Number(chatLookbackSelect.value || 0);

  // 确保提交前草稿已写入存储：在未收到最终 done 前不删除草稿，退出终端也可恢复
  writeComposerDraftSyncAndAsync({
    text: rawText,
    deviceId: devId,
    lookback: String(lookbackVal || 30),
    images,
    files: attachments,
    updatedAt: Date.now(),
  });
  const submitDraftRev = appState.draftRevision;

  // Optimistically render user bubble + animated loading & stage timeline immediately
  chatWelcome.hidden = true;
  chatMessages.hidden = false;
  if (!existingTrace) chatMessages.replaceChildren();
  const optUserRow = buildUserMessageRow({
    prompt: text || (attachments.length ? "已上传文件" : ""),
    fileChips: attachments.map((f) => `${f.name} (${Math.max(1, Math.round((f.size_bytes || 0) / 1024))} B)`),
    localDataUrls: images.map((i) => i.data_url),
  });
  const initSteps = [
    { node: "engineer_text", label: "语义解析", status: text ? "running" : "skipped", detail: "", elapsed_ms: 0 },
    { node: "data", label: "时序分析", status: devId && lookbackVal > 0 ? "running" : "skipped", detail: devId && lookbackVal > 0 ? "" : "无时序", elapsed_ms: 0 },
    { node: "safety_notice", label: "安全校验", status: devId && lookbackVal > 0 ? "pending" : "skipped", detail: devId && lookbackVal > 0 ? "" : "无时序", elapsed_ms: 0 },
    { node: "vision", label: "视觉识别", status: images.length ? "running" : "skipped", detail: images.length ? "" : "无图片", elapsed_ms: 0 },
    { node: "evidence_merge", label: "证据融合", status: "pending", detail: "", elapsed_ms: 0 },
    { node: "manual", label: "规程检索", status: "pending", detail: "", elapsed_ms: 0 },
    { node: "reasoner", label: "综合归因", status: "pending", detail: "", elapsed_ms: 0 },
    { node: "assistant_reply", label: "生成答复", status: "pending", detail: "", elapsed_ms: 0 },
    { node: "rule_reviewer", label: "格式护栏", status: "pending", detail: "", elapsed_ms: 0 },
    { node: "archiver", label: "归档保存", status: "pending", detail: "", elapsed_ms: 0 },
  ];
  const liveCard = buildLiveAssistantCard(initSteps, Date.now());
  chatMessages.append(optUserRow, liveCard.row);
  chatStream.scrollTop = chatStream.scrollHeight;

  appState.inFlightSubmit = {
    prevTraceId: existingTrace,
    prevArchive,
    text,
    rawText,
    images,
    attachments,
    devId,
    lookbackVal,
    submitDraftRev,
    optUserRow,
    liveCard,
  };

  chatInput.value = "";
  autoResizeChatInput();
  appState.pendingImages = [];
  appState.pendingFiles = [];
  renderPendingAttachments();

  try {
    let res;
    if (!existingTrace) {
      res = await apiFetch("/api/diagnose", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          client_id: clientId,
          device_id: devId,
          user_query: text,
          lookback_minutes: devId ? lookbackVal : 0,
          images,
          attachments,
        }),
      });
    } else {
      const body = { client_id: clientId, message: text, images, attachments };
      if (lookbackVal > 0 && appState.activeArchive?.summary?.device_id && appState.activeArchive.summary.device_id !== "GENERAL-QA") {
        body.lookback_minutes = lookbackVal;
      }
      res = await apiFetch(`/api/archives/${encodeURIComponent(existingTrace)}/turns`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
    }

    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      rollbackFailedSubmit(err.detail || "提交失败，已恢复至发送前状态");
      return;
    }

    const sum = await res.json();
    images.forEach((img, idx) => {
      imageObjectUrlCache.set(`${sum.trace_id}/img-${priorImgCount + idx + 1}`, img.data_url);
    });
    appState.currentTraceId = sum.trace_id;
    syncHeader();
    fetchArchives();
    connectArchiveStream(sum.trace_id, liveCard);
  } catch {
    rollbackFailedSubmit("未连接服务，已恢复至发送前状态");
  }
});

async function fetchArchives() {
  try {
    const res = await apiFetch("/api/archives");
    if (!res.ok) return;
    appState.archives = await res.json();
    renderHistoryList();
  } catch { /* ignore */ }
}

function renderHistoryList() {
  const q = appState.historyQuery.trim().toLowerCase();
  const filtered = (appState.archives || []).filter((item) => {
    if (appState.historyFilter === "DANGER" && item.alert_severity !== "DANGER") return false;
    if (appState.historyFilter === "NOTICE" && item.alert_severity !== "NOTICE") return false;
    if (!q) return true;
    const hay = `${item.headline} ${item.device_id} ${FAILURE_LABELS[item.failure_mode] || ""}`.toLowerCase();
    return hay.includes(q);
  });

  historyEmptyEl.hidden = filtered.length > 0;
  historyListEl.replaceChildren(
    ...filtered.map((item) => {
      const li = document.createElement("li");
      const btn = el("button", "history-trigger");
      btn.type = "button";
      btn.setAttribute("aria-current", String(item.trace_id === appState.currentTraceId));

      const head = el("div", "history-head");
      head.appendChild(el("span", "history-headline", item.headline || item.device_id || item.trace_id));
      const sevCls = item.alert_severity === "DANGER" ? "tag-critical" : item.alert_severity === "NOTICE" ? "tag-warning" : "tag-muted";
      head.appendChild(el("span", `tag-pill ${sevCls}`, ALERT_LABELS[item.alert_severity] || item.status));

      const devLabel = item.device_id === "GENERAL-QA" ? "无设备" : item.device_id;
      const metaTxt = `${devLabel} · ${item.turn_count || 1}轮 · ${(item.archived_at || item.end_time || "").slice(5, 16).replace("T", " ")}`;
      btn.append(head, el("span", "history-meta num", metaTxt));
      btn.addEventListener("click", () => openArchiveSession(item.trace_id));
      li.appendChild(btn);
      return li;
    })
  );
}

historySearchInput.addEventListener("input", () => {
  appState.historyQuery = historySearchInput.value;
  renderHistoryList();
});

for (const chip of historyFiltersEl.querySelectorAll("button[data-hfilter]")) {
  chip.addEventListener("click", () => {
    appState.historyFilter = chip.dataset.hfilter || "ALL";
    for (const b of historyFiltersEl.querySelectorAll("button[data-hfilter]")) {
      b.setAttribute("aria-pressed", String(b === chip));
    }
    renderHistoryList();
  });
}

/* ---------------- 6. 工单 ---------------- */
function syncMobileToggleResolvedBtn() {
  toggleResolvedBtn.setAttribute("aria-pressed", String(appState.includeResolved));
  toggleResolvedBtn.textContent = appState.includeResolved ? "✓ 含已消除" : "含已消除";
}

function renderMobileTickets(opts = {}) {
  const payload = appState.alerts || { active_total: 0, held_count: 0, items: [] };
  const activeTotal = Number(payload.active_total || 0);
  const heldCount = Number(payload.held_count || 0);

  navTicketsBadge.textContent = String(activeTotal);
  navTicketsBadge.hidden = activeTotal === 0;

  if (activeTotal === 0 && heldCount === 0) {
    ticketsStatusEl.textContent = "正常";
    ticketsStatusEl.className = "status-pill tag-ok num";
  } else {
    ticketsStatusEl.textContent = heldCount > 0 ? `待处理 ${activeTotal} · 屏蔽 ${heldCount}` : `待处理 ${activeTotal}`;
    ticketsStatusEl.className = activeTotal > 0 ? "status-pill tag-critical num" : "status-pill tag-muted num";
  }

  const ae = document.activeElement;
  const isEditing = Boolean(ae && ticketsListEl.contains(ae) && ["INPUT", "TEXTAREA", "SELECT"].includes(ae.tagName));
  if (!opts.force && isEditing) return;

  const items = payload.items || [];
  ticketsListEl.hidden = items.length === 0;
  ticketsEmptyEl.hidden = items.length > 0;

  ticketsListEl.replaceChildren(
    ...items.map((item) => {
      const isHeld = item.status === "MAINTENANCE_HOLD";
      const isResolved = item.status === "RESOLVED";
      const acts = item.available_actions || { can_hold: !isResolved, can_clear_by_wo: !isResolved && item.source !== "SCADA_MONITOR" };

      const card = el("article", `ticket-card${isHeld ? " is-held" : ""}`);
      const head = el("div", "ticket-head");
      const devBtn = el("button", "link-btn num", item.device_display_name || item.device_id);
      devBtn.type = "button";
      devBtn.addEventListener("click", () => {
        appState.selectedDeviceId = item.device_id;
        appState.userPickedDevice = true;
        switchView("devices");
      });

      const sevPill = el("span", `tag-pill ${item.severity === "CRITICAL" ? "tag-critical" : "tag-warning"}`, item.severity === "CRITICAL" ? "严重" : "警告");
      head.append(devBtn, sevPill);

      const desc = el("div", "", `${item.error_category || "异常"} · ${item.title || ""}`);
      const meta = el("div", "muted num", `${item.device_location || "—"} · ${item.reporter || SOURCE_LABELS[item.source] || item.source}`);

      let stPill;
      if (isResolved) stPill = el("span", "tag-pill tag-ok", `已消除${item.work_order_id ? ` (${item.work_order_id})` : ""}`);
      else if (isHeld) stPill = el("span", "tag-pill tag-muted", "待维修");
      else if (acts.auto_clear_on_recover || item.source === "SCADA_MONITOR") stPill = el("span", "tag-pill tag-critical", "系统报警");
      else stPill = el("span", "tag-pill tag-warning", "待处理");

      const actRow = el("div", "ticket-actions");
      if (!isResolved && acts.can_hold) {
        const holdBtn = el("button", "btn-secondary btn-sm", isHeld ? "解除屏蔽" : "待维修");
        holdBtn.type = "button";
        holdBtn.addEventListener("click", () => updateMobileIncidentStatus(item.incident_id, {
          status: isHeld ? "OPEN" : "MAINTENANCE_HOLD",
          actor: "手机端",
          note: isHeld ? "解除屏蔽" : "待维修",
        }, holdBtn));
        actRow.appendChild(holdBtn);
      }
      if (!isResolved && acts.can_clear_by_wo) {
        const box = el("div", "inline-wo-wrap");
        const woInput = document.createElement("input");
        woInput.type = "text";
        woInput.className = "wo-inline-input num";
        woInput.placeholder = "工单号";
        woInput.value = appState.woDrafts[item.incident_id] ?? "";
        woInput.addEventListener("input", () => { appState.woDrafts[item.incident_id] = woInput.value; });
        const clrBtn = el("button", "btn-primary btn-sm", "清除");
        clrBtn.type = "button";
        clrBtn.addEventListener("click", () => {
          const wo = woInput.value.trim();
          if (!wo) { woInput.focus(); return; }
          delete appState.woDrafts[item.incident_id];
          updateMobileIncidentStatus(item.incident_id, {
            status: "RESOLVED",
            work_order_id: wo,
            actor: "手机端",
            note: `工单 ${wo}`,
          }, clrBtn);
        });
        box.append(woInput, clrBtn);
        actRow.appendChild(box);
      }

      const askBtn = el("button", "chip btn-xs", "问助理");
      askBtn.type = "button";
      askBtn.addEventListener("click", () => {
        startNewChat(item.device_id, `${item.device_id}：${item.title}`);
      });
      actRow.appendChild(askBtn);

      card.append(head, desc, meta, stPill, actRow);
      return card;
    })
  );
}

async function updateMobileIncidentStatus(incidentId, payload, triggerBtn = null) {
  if (triggerBtn) triggerBtn.disabled = true;
  try {
    const res = await apiFetch(
      `/api/incidents/${encodeURIComponent(incidentId)}/status?include_resolved=${appState.includeResolved}`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      }
    );
    if (res.ok) {
      const data = await res.json();
      appState.alerts = data.alerts;
      renderMobileTickets({ force: true });
    }
  } finally {
    if (triggerBtn && triggerBtn.isConnected) triggerBtn.disabled = false;
  }
}

async function refreshAlerts(opts = {}) {
  try {
    const res = await apiFetch(`/api/alerts?include_resolved=${appState.includeResolved}`);
    if (!res.ok) return;
    appState.alerts = await res.json();
    renderMobileTickets(opts);
  } catch { /* ignore */ }
}

toggleResolvedBtn.addEventListener("click", () => {
  appState.includeResolved = !appState.includeResolved;
  syncMobileToggleResolvedBtn();
  refreshAlerts({ force: true });
});
syncMobileToggleResolvedBtn();

openReportBtn.addEventListener("click", () => {
  repErrorEl.hidden = true;
  if (!repDeviceInput.value.trim() && appState.devices.length > 0) {
    repDeviceInput.value = appState.selectedDeviceId || appState.devices[0].device_id;
  }
  repTitleInput.value = "";
  repDetailInput.value = "";
  reportDialog.showModal();
});
closeReportBtn.addEventListener("click", () => reportDialog.close());

reportForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  repErrorEl.hidden = true;
  const res = await apiFetch(`/api/incidents?include_resolved=${appState.includeResolved}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      device_id: repDeviceInput.value.trim(),
      severity: repSeverity.value,
      title: repTitleInput.value.trim(),
      detail: repDetailInput.value.trim(),
      reporter: repReporter.value.trim() || "手机巡检",
      source: "MANUAL_SAFETY",
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    repErrorEl.textContent = err.detail || "上报失败";
    repErrorEl.hidden = false;
    return;
  }
  const data = await res.json();
  appState.alerts = data.alerts;
  renderMobileTickets({ force: true });
  reportDialog.close();
});

/* ---------------- 7. 设备实时曲线与通道指标 ---------------- */
function parseNaiveMs(iso) {
  if (!iso) return NaN;
  const d = new Date(String(iso).trim().replace(" ", "T"));
  return Number.isNaN(d.getTime()) ? NaN : d.getTime();
}

function formatMsLocal(ms) {
  const d = new Date(ms);
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function formatShortTime(ms) {
  const d = new Date(ms);
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function linearSlopePerMin(points, key) {
  if (!points || points.length < 2) return 0;
  const n = points.length;
  const t0 = points[0].ms;
  let sx = 0, sy = 0, sxx = 0, sxy = 0;
  for (const pt of points) {
    const x = (pt.ms - t0) / 60_000;
    const y = Number(pt[key]);
    sx += x; sy += y; sxx += x * x; sxy += x * y;
  }
  const den = n * sxx - sx * sx;
  return Math.abs(den) < 1e-9 ? 0 : (n * sxy - sx * sy) / den;
}

function getDefaultSpanMs() {
  return Math.max(1, Number(appState.defaultWindowMinutes || 15)) * 60_000;
}

function getVisibleChannels() {
  if (!appState.channelGroup || appState.channelGroup === "all") return appState.channelSchemas || [];
  return (appState.channelSchemas || []).filter((c) => c.group === appState.channelGroup);
}

function syncMobileChannelSchemas(schemas) {
  if (!Array.isArray(schemas) || schemas.length === 0) return false;
  const prevKeys = appState.channelSchemas.map((c) => c.key).join("|");
  const nextKeys = schemas.map((c) => c.key).join("|");
  appState.channelSchemas = schemas;

  const keep = new Set(schemas.map((c) => c.key));
  for (const k of Array.from(chartStates.keys())) {
    if (!keep.has(k)) chartStates.delete(k);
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
    if (prev) Object.assign(prev, meta);
    else {
      chartStates.set(ch.key, {
        ...meta,
        followLive: true,
        spanMs: getDefaultSpanMs(),
        viewStartMs: 0,
        viewEndMs: 0,
        earliestMs: 0,
        latestMs: 0,
        liveLagMs: 0,
        axisPinnedRight: true,
        axisRatio: 1.0,
        axisMs: 0,
        points: [],
        fetchTimer: null,
      });
    }
  }
  if (prevKeys !== nextKeys) renderMobileChannelFilterButtons();
  return prevKeys !== nextKeys;
}

function renderMobileChannelFilterButtons() {
  const schemas = appState.channelSchemas || [];
  mobileChannelFilters.hidden = schemas.length === 0;
  if (mobileChannelFilters.hidden) {
    mobileChannelFilters.replaceChildren();
    return;
  }
  const groups = [];
  schemas.forEach((ch) => {
    const g = ch.group || "默认";
    if (!groups.includes(g)) groups.push(g);
  });
  if (appState.channelGroup !== "all" && !groups.includes(appState.channelGroup)) appState.channelGroup = "all";
  const defs = [{ id: "all", label: `全部 ${schemas.length}` }, ...groups.map((g) => ({ id: g, label: g }))];
  mobileChannelFilters.replaceChildren(
    ...defs.map((d) => {
      const b = el("button", "chip btn-xs", d.label);
      b.type = "button";
      b.setAttribute("aria-pressed", String(appState.channelGroup === d.id));
      b.addEventListener("click", () => {
        appState.channelGroup = d.id;
        renderMobileChannelFilterButtons();
        buildMobileChartsGrid();
      });
      return b;
    })
  );
}

function populateMobileDeviceSelectors() {
  const devs = appState.devices || [];
  mobileKnownDevices.replaceChildren(...devs.map((d) => { const o = document.createElement("option"); o.value = d.device_id; return o; }));

  const prevChatDev = chatDeviceSelect.value || appState.pendingRestoredDeviceId;
  chatDeviceSelect.replaceChildren(el("option", "", "无"));
  chatDeviceSelect.options[0].value = "";
  devs.forEach((d) => {
    const opt = document.createElement("option");
    opt.value = d.device_id;
    opt.textContent = d.display_name && d.display_name !== d.device_id ? `${d.device_id} · ${d.display_name}` : d.device_id;
    chatDeviceSelect.appendChild(opt);
  });
  if (prevChatDev && devs.some((d) => d.device_id === prevChatDev)) {
    chatDeviceSelect.value = prevChatDev;
    appState.pendingRestoredDeviceId = "";
  }
  syncChatLookbackVisibility();

  mobileDeviceSelect.replaceChildren();
  if (devs.length === 0) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = "无设备";
    mobileDeviceSelect.appendChild(opt);
    appState.selectedDeviceId = "";
    return;
  }
  devs.forEach((d) => {
    const opt = document.createElement("option");
    opt.value = d.device_id;
    opt.textContent = d.display_name && d.display_name !== d.device_id ? `${d.device_id} · ${d.display_name}` : d.device_id;
    mobileDeviceSelect.appendChild(opt);
  });
  const cur = devs.find((d) => d.device_id === appState.selectedDeviceId);
  const firstWithData = devs.find((d) => Number(d.point_count || 0) > 0);
  if (!cur) appState.selectedDeviceId = (firstWithData || devs[0]).device_id;
  else if (!appState.userPickedDevice && Number(cur.point_count || 0) === 0 && firstWithData) appState.selectedDeviceId = firstWithData.device_id;
  mobileDeviceSelect.value = appState.selectedDeviceId;

  const activeDev = devs.find((d) => d.device_id === appState.selectedDeviceId);
  if (activeDev?.channels?.length) syncMobileChannelSchemas(activeDev.channels);
  updateMobileDeviceStatusBar();
}

function updateMobileDeviceStatusBar() {
  const dev = appState.devices.find((d) => d.device_id === appState.selectedDeviceId);
  if (!dev) {
    mobileDeviceDot.className = "status-dot";
    mobileDeviceReadout.textContent = "无设备";
    return;
  }
  const fInfo = FRESHNESS_LABELS[dev.freshness] || FRESHNESS_LABELS.NO_DATA;
  const st = dev.latest_state || "NORMAL";
  const dotCls = st === "CRITICAL_CAVITATION" || st === "TRIP_SHUTDOWN" || (dev.latest_alarm && dev.latest_alarm !== "NONE") ? "critical" : fInfo.dot;
  mobileDeviceDot.className = `status-dot ${dotCls}`;
  const maxTxt = dev.max_time ? dev.max_time.replace("T", " ").slice(11, 19) : "—";
  mobileDeviceReadout.textContent = `${dev.location || "—"} · ${maxTxt} · ${Number(dev.point_count || 0)}帧`;
}

function buildMobileChartsGrid() {
  const visible = getVisibleChannels();
  if (visible.length === 0) {
    const empty = el("div", "empty-panel");
    empty.append(el("strong", "", "无设备"));
    mobileChartsGrid.replaceChildren(empty);
    return;
  }
  mobileChartsGrid.replaceChildren(
    ...visible.map((ch) => {
      const card = el("div", "chart-card");
      const head = el("div", "chart-card-head");
      head.appendChild(el("span", "chart-card-title", `${ch.label || ch.key} (${ch.unit || ""})`));
      const valSpan = el("strong", "num", "—");
      valSpan.id = `mch-val-${ch.key}`;
      head.appendChild(valSpan);

      const tools = el("div", "chart-card-tools");
      const rangeSpan = el("span", "muted num", "实时");
      rangeSpan.id = `mch-range-${ch.key}`;
      const btnWrap = el("div", "toolbar-actions");
      const zoomInBtn = el("button", "chip btn-xs num", "+");
      zoomInBtn.type = "button";
      zoomInBtn.ariaLabel = `放大 ${ch.label}`;
      zoomInBtn.addEventListener("click", () => zoomMobileChart(ch.key, 0.7));
      const zoomOutBtn = el("button", "chip btn-xs num", "−");
      zoomOutBtn.type = "button";
      zoomOutBtn.ariaLabel = `缩小 ${ch.label}`;
      zoomOutBtn.addEventListener("click", () => zoomMobileChart(ch.key, 1.4));
      const metricsBtn = el("button", "chip btn-xs", "指标");
      metricsBtn.type = "button";
      metricsBtn.addEventListener("click", () => openMobileChannelMetrics(ch.key));
      const syncBtn = el("button", "chip btn-xs", "同步");
      syncBtn.type = "button";
      syncBtn.addEventListener("click", () => syncAllMobileChartsTo(ch.key));
      btnWrap.append(zoomInBtn, zoomOutBtn, metricsBtn, syncBtn);
      tools.append(rangeSpan, btnWrap);

      const wrap = el("div", "chart-canvas-wrap");
      const canvas = document.createElement("canvas");
      canvas.className = "chart-canvas";
      canvas.id = `mch-canvas-${ch.key}`;
      attachMobileChartInteractions(canvas, ch.key);
      wrap.appendChild(canvas);

      card.append(head, tools, wrap);
      return card;
    })
  );
  renderAllMobileCharts();
}

function getSampleAtOrBefore(pts, targetMs) {
  if (!pts.length) return null;
  let best = pts[0];
  let bestDiff = Math.abs(pts[0].ms - targetMs);
  for (let i = 1; i < pts.length; i += 1) {
    const diff = Math.abs(pts[i].ms - targetMs);
    if (diff < bestDiff) { bestDiff = diff; best = pts[i]; }
    if (pts[i].ms > targetMs && diff > bestDiff) break;
  }
  return bestDiff > 60_000 ? null : best;
}

function renderMobileChartCanvas(key) {
  const st = chartStates.get(key);
  const canvas = document.getElementById(`mch-canvas-${key}`);
  if (!st || !canvas) return;
  const rect = canvas.getBoundingClientRect();
  const width = Math.max(240, Math.floor(rect.width || 320));
  const height = Math.max(130, Math.floor(rect.height || 170));
  const dpr = window.devicePixelRatio || 1;
  if (canvas.width !== width * dpr || canvas.height !== height * dpr) {
    canvas.width = width * dpr;
    canvas.height = height * dpr;
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  const isDark = document.documentElement.dataset.theme === "dark";
  const bg = isDark ? "#1b1f24" : "#ffffff";
  const gridColor = isDark ? "#2d343e" : "#e6eaef";
  const textColor = isDark ? "#98a1ab" : "#656d76";
  const axisColor = isDark ? "#6ba3d6" : "#2b547e";
  const pad = { top: 18, right: 12, bottom: 22, left: 42 };
  const plotW = Math.max(40, width - pad.left - pad.right);
  const plotH = Math.max(40, height - pad.top - pad.bottom);

  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, width, height);

  const visiblePts = (st.points || [])
    .map((p) => ({ ms: parseNaiveMs(p.ts), ts: p.ts, v: p[key] }))
    .filter((pt) => Number.isFinite(pt.ms) && Number.isFinite(pt.v) && pt.ms >= st.viewStartMs && pt.ms <= st.viewEndMs)
    .sort((a, b) => a.ms - b.ms);

  const rangeEl = document.getElementById(`mch-range-${key}`);
  if (rangeEl && st.viewEndMs > st.viewStartMs) {
    rangeEl.textContent = `${formatShortTime(st.viewStartMs)}~${formatShortTime(st.viewEndMs)}`;
  }

  const axisPt = Number.isFinite(st.axisMs) ? getSampleAtOrBefore(visiblePts, st.axisMs) : null;
  const valEl = document.getElementById(`mch-val-${key}`);
  if (valEl) {
    const shown = axisPt ? axisPt.v : (visiblePts.length ? visiblePts[visiblePts.length - 1].v : null);
    valEl.textContent = shown !== null ? `${shown} ${st.unit}` : "—";
  }

  if (!st.viewEndMs || st.viewEndMs <= st.viewStartMs) return;
  const toX = (ms) => pad.left + ((ms - st.viewStartMs) / Math.max(1000, st.viewEndMs - st.viewStartMs)) * plotW;

  if (visiblePts.length > 0) {
    const dz = st.danger_zones || {};
    const refs = [dz.warn, dz.trip].filter(Number.isFinite);
    const vals = visiblePts.map((p) => p.v);
    let lo = Math.min(...vals);
    let hi = Math.max(...vals);
    for (const ref of refs) {
      if (Math.abs(ref - (lo + hi) * 0.5) <= Math.max(st.minSpan * 2.5, (hi - lo) * 3)) {
        lo = Math.min(lo, ref);
        hi = Math.max(hi, ref);
      }
    }
    const center = (lo + hi) * 0.5;
    const span = Math.max(st.minSpan || 2, (hi - lo) * 1.3);
    const minY = center - span * 0.5;
    const maxY = center + span * 0.5;
    const toY = (v) => pad.top + (1 - (v - minY) / Math.max(1e-6, maxY - minY)) * plotH;

    ctx.strokeStyle = gridColor;
    ctx.lineWidth = 1;
    ctx.fillStyle = textColor;
    ctx.font = "10px Consolas, monospace";
    for (let i = 0; i <= 3; i += 1) {
      const yVal = minY + ((maxY - minY) * i) / 3;
      const py = toY(yVal);
      ctx.beginPath();
      ctx.moveTo(pad.left, py);
      ctx.lineTo(width - pad.right, py);
      ctx.stroke();
      ctx.fillText(yVal.toFixed(st.dec >= 2 ? 1 : 0), 4, py + 3);
    }

    if (Number.isFinite(dz.warn) && dz.warn >= minY && dz.warn <= maxY) {
      ctx.save(); ctx.setLineDash([4, 3]); ctx.strokeStyle = "#d97706";
      ctx.beginPath(); ctx.moveTo(pad.left, toY(dz.warn)); ctx.lineTo(width - pad.right, toY(dz.warn)); ctx.stroke();
      ctx.restore();
    }
    if (Number.isFinite(dz.trip) && dz.trip >= minY && dz.trip <= maxY) {
      ctx.save(); ctx.setLineDash([4, 3]); ctx.strokeStyle = "#dc2626";
      ctx.beginPath(); ctx.moveTo(pad.left, toY(dz.trip)); ctx.lineTo(width - pad.right, toY(dz.trip)); ctx.stroke();
      ctx.restore();
    }

    ctx.strokeStyle = st.color;
    ctx.lineWidth = 1.8;
    ctx.beginPath();
    visiblePts.forEach((pt, idx) => {
      const x = toX(pt.ms);
      const y = toY(pt.v);
      if (idx === 0 || pt.ms - visiblePts[idx - 1].ms > 90_000) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    if (axisPt && Number.isFinite(st.axisMs)) {
      const axX = Math.max(pad.left, Math.min(width - pad.right, toX(st.axisMs)));
      ctx.strokeStyle = axisColor;
      ctx.lineWidth = 1.6;
      ctx.beginPath(); ctx.moveTo(axX, pad.top); ctx.lineTo(axX, pad.top + plotH); ctx.stroke();
      ctx.fillStyle = axisColor;
      ctx.beginPath(); ctx.arc(axX, toY(axisPt.v), 4, 0, Math.PI * 2); ctx.fill();
    }
  } else {
    ctx.fillStyle = textColor;
    ctx.font = "11px Consolas, monospace";
    ctx.fillText(formatShortTime(st.viewStartMs), pad.left, height - 6);
  }
}

function renderAllMobileCharts() {
  for (const key of chartStates.keys()) renderMobileChartCanvas(key);
  if (appState.activeMetricsKey && mcmDialog.open) renderMobileChannelMetrics(appState.activeMetricsKey);
}

function getMobileDataBounds(st) {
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

function clampMobileAxisToDataBounds(st) {
  if (!st || !Number.isFinite(st.viewStartMs) || !Number.isFinite(st.viewEndMs) || st.viewEndMs <= st.viewStartMs) return;
  const { lo, hi } = getMobileDataBounds(st);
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

function mergeMobileSeriesPoints(existing, incoming, keepStartMs, keepEndMs) {
  const byTs = new Map();
  (existing || []).forEach((p) => { const ms = parseNaiveMs(p.ts); if (Number.isFinite(ms)) byTs.set(ms, p); });
  (incoming || []).forEach((p) => { const ms = parseNaiveMs(p.ts); if (Number.isFinite(ms)) byTs.set(ms, p); });
  return Array.from(byTs.entries())
    .filter(([ms]) => (!Number.isFinite(keepStartMs) || ms >= keepStartMs) && (!Number.isFinite(keepEndMs) || ms <= keepEndMs))
    .sort((a, b) => a[0] - b[0])
    .slice(-1500)
    .map(([, p]) => p);
}

let mobileContextKey = "";
function hideMobileChartContextMenu() {
  if (!mobileChartContextMenu) return;
  mobileChartContextMenu.hidden = true;
  mobileContextKey = "";
}

function openMobileChartContextMenu(key, clientX, clientY) {
  if (!mobileChartContextMenu) return;
  mobileContextKey = key;
  const x = Math.max(8, Math.min(clientX, window.innerWidth - 196));
  const y = Math.max(8, Math.min(clientY, window.innerHeight - 190));
  mobileChartContextMenu.style.left = `${x}px`;
  mobileChartContextMenu.style.top = `${y}px`;
  mobileChartContextMenu.hidden = false;
}

if (mobileChartContextMenu) {
  mobileChartContextMenu.addEventListener("click", (ev) => {
    const btn = ev.target.closest("button[data-mact]");
    if (!btn) return;
    const act = btn.dataset.mact;
    const key = mobileContextKey;
    hideMobileChartContextMenu();
    const st = chartStates.get(key);
    if (act === "sync-all" && st) {
      syncAllMobileChartsTo(key);
    } else if (act === "metrics" && key) {
      openMobileChannelMetrics(key);
    } else if (act === "reset-axis" && st) {
      st.axisPinnedRight = true;
      st.axisRatio = 1.0;
      st.liveLagMs = 0;
      if (st.latestMs > 0) {
        st.followLive = true;
        st.viewEndMs = st.latestMs;
        st.viewStartMs = st.viewEndMs - st.spanMs;
      }
      st.axisMs = st.viewEndMs;
      clampMobileAxisToDataBounds(st);
      renderMobileChartCanvas(key);
      if (appState.activeMetricsKey === key && mcmDialog.open) renderMobileChannelMetrics(key);
    } else if (act === "live-all") {
      loadActiveDeviceSeriesAndStream();
    }
  });
}
document.addEventListener("pointerdown", (ev) => {
  if (mobileChartContextMenu && !mobileChartContextMenu.hidden && !mobileChartContextMenu.contains(ev.target)) {
    hideMobileChartContextMenu();
  }
});

function zoomMobileChart(key, factor) {
  const st = chartStates.get(key);
  if (!st || st.viewEndMs <= st.viewStartMs) return;
  const oldSpan = st.viewEndMs - st.viewStartMs;
  const newSpan = Math.max(10_000, Math.min(30 * 86_400_000, Math.round(oldSpan * factor)));
  const { lo, hi } = getMobileDataBounds(st);
  const rawAnchor = st.axisPinnedRight ? (st.latestMs || st.viewEndMs) : (st.axisMs || (st.viewStartMs + oldSpan * 0.5));
  const anchorMs = Math.max(lo, Math.min(hi, rawAnchor));
  const r = Math.max(0.0, Math.min(1.0, (anchorMs - st.viewStartMs) / Math.max(1000, oldSpan)));
  st.spanMs = newSpan;
  st.viewStartMs = Math.round(anchorMs - r * newSpan);
  st.viewEndMs = st.viewStartMs + newSpan;
  st.axisMs = anchorMs;
  clampMobileAxisToDataBounds(st);
  if (st.followLive && st.latestMs > 0) {
    st.liveLagMs = st.axisPinnedRight ? 0 : (st.latestMs - st.viewEndMs);
  }
  renderMobileChartCanvas(key);
  if (appState.activeMetricsKey === key && mcmDialog.open) renderMobileChannelMetrics(key);
  scheduleMobileChartFetch(key);
}

function syncAllMobileChartsTo(sourceKey) {
  const src = chartStates.get(sourceKey);
  if (!src) return;
  clampMobileAxisToDataBounds(src);
  const { hi } = getMobileDataBounds(src);
  const touchesLive = Number.isFinite(hi) && hi > 0 && src.viewEndMs >= hi - 2000 && src.viewStartMs <= hi;
  const follow = touchesLive ? true : src.followLive;
  const liveLagMs = follow && Number.isFinite(hi) && hi > 0
    ? (src.axisPinnedRight ? 0 : (hi - src.viewEndMs))
    : (src.liveLagMs || 0);
  for (const [k, st] of chartStates.entries()) {
    if (src.earliestMs > 0 && !st.earliestMs) st.earliestMs = src.earliestMs;
    if (src.latestMs > 0) st.latestMs = Math.max(st.latestMs || 0, src.latestMs);
    st.spanMs = src.spanMs;
    st.viewStartMs = src.viewStartMs;
    st.viewEndMs = src.viewEndMs;
    st.followLive = follow;
    st.liveLagMs = liveLagMs;
    st.axisPinnedRight = src.axisPinnedRight;
    st.axisRatio = src.axisRatio;
    st.axisMs = src.axisMs;
    if (src.points.length > 0 && st.points.length === 0) st.points = src.points.slice();
    clampMobileAxisToDataBounds(st);
    renderMobileChartCanvas(k);
    if (k !== sourceKey && !follow) scheduleMobileChartFetch(k);
  }
  if (appState.activeMetricsKey && mcmDialog.open) renderMobileChannelMetrics(appState.activeMetricsKey);
}

function attachMobileChartInteractions(canvas, key) {
  const activePointers = new Map();
  let drag = null;
  let pinch = null;
  let longPressTimer = null;
  let longPressTriggered = false;
  let justPinched = false;

  const clearLongPress = () => {
    if (longPressTimer) {
      clearTimeout(longPressTimer);
      longPressTimer = null;
    }
  };

  canvas.addEventListener("wheel", (ev) => {
    ev.preventDefault();
    zoomMobileChart(key, ev.deltaY < 0 ? 0.78 : 1.28);
  }, { passive: false });

  canvas.addEventListener("contextmenu", (ev) => {
    ev.preventDefault();
    openMobileChartContextMenu(key, ev.clientX, ev.clientY);
  });

  canvas.addEventListener("touchstart", (ev) => {
    if (ev.touches.length >= 2) ev.preventDefault();
  }, { passive: false });

  canvas.addEventListener("touchmove", (ev) => {
    if (ev.touches.length >= 2 || drag?.mode === "axis") ev.preventDefault();
  }, { passive: false });

  canvas.addEventListener("pointerdown", (ev) => {
    if (ev.button === 2) return;
    hideMobileChartContextMenu();
    const st = chartStates.get(key);
    if (!st || st.viewEndMs <= st.viewStartMs) return;
    activePointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
    try { canvas.setPointerCapture(ev.pointerId); } catch { /* ignore */ }

    if (activePointers.size === 2) {
      clearLongPress();
      drag = null;
      justPinched = true;
      const pts = Array.from(activePointers.values());
      const dist = Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y);
      const { lo, hi } = getMobileDataBounds(st);
      const origSpan = Math.max(10_000, st.viewEndMs - st.viewStartMs);
      const rawAnchor = st.axisPinnedRight ? (st.latestMs || st.viewEndMs) : (st.axisMs || (st.viewStartMs + origSpan * 0.5));
      const anchorMs = Math.max(lo, Math.min(hi, rawAnchor));
      const anchorRatio = Math.max(0.0, Math.min(1.0, (anchorMs - st.viewStartMs) / Math.max(1000, origSpan)));
      pinch = {
        startDist: Math.max(12, dist),
        origSpanMs: origSpan,
        anchorMs,
        anchorRatio,
      };
      return;
    }

    if (activePointers.size !== 1 || justPinched) return;
    longPressTriggered = false;
    const rect = canvas.getBoundingClientRect();
    const x = ev.clientX - rect.left;
    const plotW = Math.max(40, rect.width - 54);
    const curAxisX = 42 + ((st.axisMs - st.viewStartMs) / Math.max(1000, st.viewEndMs - st.viewStartMs)) * plotW;
    const mode = Math.abs(x - curAxisX) <= 18 ? "axis" : "pan";
    drag = {
      pointerId: ev.pointerId,
      mode,
      startX: ev.clientX,
      startY: ev.clientY,
      rectLeft: rect.left,
      rectWidth: rect.width,
      origStart: st.viewStartMs,
      origEnd: st.viewEndMs,
      origAxisMs: st.axisMs,
      moved: false,
    };
    const menuX = ev.clientX;
    const menuY = ev.clientY;
    clearLongPress();
    longPressTimer = setTimeout(() => {
      longPressTimer = null;
      if (!drag || drag.moved || activePointers.size !== 1 || pinch) return;
      longPressTriggered = true;
      drag = null;
      try { navigator.vibrate?.(18); } catch { /* ignore */ }
      openMobileChartContextMenu(key, menuX, menuY);
    }, 450);
  });

  canvas.addEventListener("pointermove", (ev) => {
    if (activePointers.has(ev.pointerId)) {
      activePointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
    }
    const st = chartStates.get(key);
    if (!st) return;

    if (pinch && activePointers.size >= 2) {
      const pts = Array.from(activePointers.values());
      const curDist = Math.max(12, Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y));
      const factor = pinch.startDist / curDist;
      const nextSpan = Math.max(10_000, Math.min(30 * 86_400_000, Math.round(pinch.origSpanMs * factor)));
      st.spanMs = nextSpan;
      st.viewStartMs = Math.round(pinch.anchorMs - pinch.anchorRatio * nextSpan);
      st.viewEndMs = st.viewStartMs + nextSpan;
      st.axisMs = pinch.anchorMs;
      clampMobileAxisToDataBounds(st);
      if (st.followLive && st.latestMs > 0) {
        st.liveLagMs = st.axisPinnedRight ? 0 : (st.latestMs - st.viewEndMs);
      }
      renderMobileChartCanvas(key);
      if (appState.activeMetricsKey === key && mcmDialog.open) renderMobileChannelMetrics(key);
      return;
    }

    if (!drag || ev.pointerId !== drag.pointerId) return;
    const dx = ev.clientX - drag.startX;
    const dy = ev.clientY - drag.startY;
    if (Math.hypot(dx, dy) > 8) {
      drag.moved = true;
      clearLongPress();
    } else if (Math.abs(dx) > 4) {
      drag.moved = true;
    }

    const plotW = Math.max(40, drag.rectWidth - 54);
    const { lo, hi } = getMobileDataBounds(st);
    if (drag.mode === "axis") {
      const frac = Math.max(0.0, Math.min(1.0, (ev.clientX - drag.rectLeft - 42) / plotW));
      const rawMs = st.viewStartMs + frac * (st.viewEndMs - st.viewStartMs);
      const visLo = Math.max(st.viewStartMs, lo);
      const visHi = Math.min(st.viewEndMs, hi);
      st.axisMs = visLo <= visHi ? Math.max(visLo, Math.min(visHi, rawMs)) : Math.max(lo, Math.min(hi, rawMs));
      clampMobileAxisToDataBounds(st);
      if (st.axisPinnedRight && st.followLive && st.latestMs > 0) {
        st.liveLagMs = 0;
        st.viewEndMs = st.latestMs;
        st.viewStartMs = st.viewEndMs - st.spanMs;
        st.axisMs = st.viewEndMs;
        clampMobileAxisToDataBounds(st);
      } else if (st.followLive && st.latestMs > 0) {
        st.liveLagMs = st.latestMs - st.viewEndMs;
      }
      renderMobileChartCanvas(key);
      if (appState.activeMetricsKey === key && mcmDialog.open) renderMobileChannelMetrics(key);
    } else if (drag.moved) {
      const span = Math.max(10_000, drag.origEnd - drag.origStart);
      const shiftMs = Math.round((dx / plotW) * span);
      let nextStart = drag.origStart - shiftMs;
      let nextEnd = drag.origEnd - shiftMs;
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
      st.axisMs = drag.origAxisMs || st.axisMs || st.viewEndMs;
      clampMobileAxisToDataBounds(st);
      renderMobileChartCanvas(key);
      if (appState.activeMetricsKey === key && mcmDialog.open) renderMobileChannelMetrics(key);
    }
  });

  const endPointer = (ev, cancelled = false) => {
    clearLongPress();
    activePointers.delete(ev.pointerId);
    if (pinch && activePointers.size < 2) {
      pinch = null;
      scheduleMobileChartFetch(key);
    }
    if (drag && ev.pointerId === drag.pointerId) {
      const moved = drag.moved;
      const mode = drag.mode;
      drag = null;
      if (!cancelled && !longPressTriggered && !justPinched) {
        if (!moved) openMobileChannelMetrics(key);
        else if (mode === "pan") scheduleMobileChartFetch(key);
      }
    }
    if (activePointers.size === 0) justPinched = false;
  };
  canvas.addEventListener("pointerup", (ev) => endPointer(ev, false));
  canvas.addEventListener("pointercancel", (ev) => endPointer(ev, true));
}

function scheduleMobileChartFetch(key) {
  const st = chartStates.get(key);
  if (!st || !appState.selectedDeviceId) return;
  if (st.fetchTimer) clearTimeout(st.fetchTimer);
  st.fetchTimer = setTimeout(async () => {
    const qs = new URLSearchParams({
      device_id: appState.selectedDeviceId,
      mode: "inspect",
      start_time: formatMsLocal(st.viewStartMs),
      end_time: formatMsLocal(st.viewEndMs),
      exact_window: "true",
    });
    try {
      const res = await apiFetch(`/api/scada/series?${qs.toString()}`);
      if (!res.ok) return;
      const data = await res.json();
      if (Array.isArray(data.series)) {
        const bMin = parseNaiveMs(data.device_bounds?.min_time);
        const bMax = parseNaiveMs(data.device_bounds?.max_time);
        if (Number.isFinite(bMin) && bMin > 0) st.earliestMs = st.earliestMs > 0 ? Math.min(st.earliestMs, bMin) : bMin;
        if (Number.isFinite(bMax) && bMax > 0) st.latestMs = Math.max(st.latestMs || 0, bMax);
        const keepLo = Math.min(st.viewStartMs, (st.latestMs || st.viewEndMs) - st.spanMs) - 60_000;
        const keepHi = Math.max(st.viewEndMs, st.latestMs || st.viewEndMs) + 120_000;
        if (data.series.length > 0 || st.points.length === 0) {
          st.points = mergeMobileSeriesPoints(st.points, data.series, keepLo, keepHi);
        }
        clampMobileAxisToDataBounds(st);
        renderMobileChartCanvas(key);
      }
    } catch { /* ignore */ }
  }, 150);
}

function renderMobileChannelMetrics(key) {
  const st = chartStates.get(key);
  if (!st) return;
  const endMs = Number.isFinite(st.axisMs) && st.axisMs > 0 ? st.axisMs : st.viewEndMs;
  const startMs = st.viewStartMs;
  const pts = (st.points || [])
    .map((p) => ({ ...p, ms: parseNaiveMs(p.ts), v: Number(p[st.key]) }))
    .filter((pt) => Number.isFinite(pt.ms) && Number.isFinite(pt.v) && pt.ms >= startMs && pt.ms <= endMs)
    .sort((a, b) => a.ms - b.ms);
  const dz = st.danger_zones || { direction: "high", warn: null, trip: null };
  const axisRaw = getSampleAtOrBefore(pts, endMs);
  const axisVal = axisRaw ? axisRaw.v : null;
  const minV = pts.length ? Math.min(...pts.map((p) => p.v)) : NaN;
  const maxV = pts.length ? Math.max(...pts.map((p) => p.v)) : NaN;
  const meanV = pts.length ? pts.reduce((a, b) => a + b.v, 0) / pts.length : NaN;
  const slope = linearSlopePerMin(pts, "v");
  const fmt = (n, d = st.dec) => (Number.isFinite(n) ? Number(n).toFixed(d) : "—");
  const valSev = (v) => {
    if (!Number.isFinite(v)) return "ok";
    if (dz.direction === "low") {
      if (Number.isFinite(dz.trip) && v <= dz.trip) return "danger";
      if (Number.isFinite(dz.warn) && v <= dz.warn) return "warn";
    } else {
      if (Number.isFinite(dz.trip) && v >= dz.trip) return "danger";
      if (Number.isFinite(dz.warn) && v >= dz.warn) return "warn";
    }
    return "ok";
  };
  const cards = [
    { label: "当前", value: `${fmt(axisVal)} ${st.unit}`, severity: valSev(axisVal) },
    { label: "均值", value: `${fmt(meanV)} ${st.unit}`, severity: valSev(meanV) },
    { label: "峰谷", value: pts.length ? `${fmt(minV)} ~ ${fmt(maxV)} ${st.unit}` : "—", severity: "ok" },
    { label: "斜率", value: `${slope >= 0 ? "+" : ""}${fmt(slope, 3)} ${st.unit}/min`, severity: Math.abs(slope) > 0.5 ? "warn" : "ok" },
    { label: "阈值", value: `${Number.isFinite(dz.warn) ? dz.warn : "—"} / ${Number.isFinite(dz.trip) ? dz.trip : "—"} ${st.unit}`, severity: valSev(axisVal) },
  ];
  mcmTitle.textContent = st.title;
  mcmRange.textContent = `${formatMsLocal(startMs).slice(11, 19)} ~ ${formatMsLocal(endMs).slice(11, 19)}`;
  mcmGrid.replaceChildren(
    ...cards.map((c) => {
      const cell = el("div", `cm-cell${c.severity === "danger" ? " is-danger" : c.severity === "warn" ? " is-warn" : ""}`);
      cell.append(el("span", "", c.label), el("strong", "num", c.value));
      return cell;
    })
  );
}

function openMobileChannelMetrics(key) {
  appState.activeMetricsKey = key;
  renderMobileChannelMetrics(key);
  if (!mcmDialog.open) mcmDialog.showModal();
}
closeMcmBtn.addEventListener("click", () => { appState.activeMetricsKey = ""; mcmDialog.close(); });

async function loadActiveDeviceSeriesAndStream() {
  if (scadaStreamController) { scadaStreamController.abort(); scadaStreamController = null; }
  const devId = appState.selectedDeviceId;
  if (!devId) { buildMobileChartsGrid(); return; }
  const lookback = Math.max(1, Number(appState.defaultWindowMinutes || 15));
  const qs = new URLSearchParams({ device_id: devId, mode: "live", lookback_minutes: String(lookback) });
  try {
    const res = await apiFetch(`/api/scada/series?${qs.toString()}`);
    if (!res.ok) return;
    const data = await res.json();
    if (Array.isArray(data.channels)) syncMobileChannelSchemas(data.channels);
    const pts = Array.isArray(data.series) ? data.series : [];
    const bMinMs = parseNaiveMs(data.device_bounds?.min_time);
    const bMaxMs = parseNaiveMs(data.device_bounds?.max_time || data.end_time);
    const firstPtMs = pts.length ? parseNaiveMs(pts[0].ts) : NaN;
    const endMs = Number.isFinite(bMaxMs) ? bMaxMs : Date.now();
    const minMs = Number.isFinite(bMinMs) ? bMinMs : (Number.isFinite(firstPtMs) ? firstPtMs : (endMs - getDefaultSpanMs()));
    const startMs = parseNaiveMs(data.start_time) || (endMs - getDefaultSpanMs());
    for (const st of chartStates.values()) {
      st.points = pts.slice();
      st.earliestMs = Number.isFinite(minMs) ? minMs : 0;
      st.latestMs = endMs;
      st.liveLagMs = 0;
      st.viewStartMs = startMs;
      st.viewEndMs = endMs;
      st.spanMs = Math.max(60_000, endMs - startMs);
      st.followLive = true;
      st.axisPinnedRight = true;
      st.axisRatio = 1.0;
      st.axisMs = endMs;
      clampMobileAxisToDataBounds(st);
    }
    buildMobileChartsGrid();
    startMobileScadaSse(devId, data.latest_point?.ts || data.end_time || "");
  } catch { /* ignore */ }
}

async function startMobileScadaSse(devId, afterTs) {
  if (scadaStreamController) scadaStreamController.abort();
  const ctrl = new AbortController();
  scadaStreamController = ctrl;
  const base = await resolveLanBaseUrl();
  const headers = new Headers();
  if (lanState.key) headers.set("X-PHM-Key", lanState.key);
  headers.set("X-PHM-Device", getDeviceHeaderId());
  const qs = new URLSearchParams({ device_id: devId, after_ts: afterTs || "" });
  try {
    const res = await fetch(`${base}/api/scada/stream?${qs.toString()}`, {
      headers,
      credentials: "include",
      signal: ctrl.signal,
    });
    if (!res.ok || !res.body) return;
    const reader = res.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buf = "";
    while (!ctrl.signal.aborted) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const chunks = buf.split("\n\n");
      buf = chunks.pop() || "";
      for (const chunk of chunks) {
        if (chunk.startsWith("event: reset")) {
          if (appState.activeView === "devices" && appState.selectedDeviceId === devId) loadActiveDeviceSeriesAndStream();
          return;
        }
        const dataLine = chunk.split("\n").find((l) => l.startsWith("data: "));
        if (!dataLine) continue;
        try {
          const msg = JSON.parse(dataLine.slice(6));
          if (msg.point && msg.device_id === appState.selectedDeviceId) {
            const pt = msg.point;
            const ptMs = parseNaiveMs(pt.ts);
            if (!Number.isFinite(ptMs)) continue;
            for (const st of chartStates.values()) {
              if (!st.earliestMs) st.earliestMs = ptMs;
              const last = st.points[st.points.length - 1];
              if (!last || last.ts !== pt.ts) st.points.push(pt);
              else st.points[st.points.length - 1] = pt;
              if (st.points.length > 1500) st.points.shift();
              st.latestMs = Math.max(st.latestMs || 0, ptMs);
              if (st.followLive) {
                const span = Math.max(10_000, st.spanMs || getDefaultSpanMs());
                const nextEndMs = st.axisPinnedRight ? ptMs : (ptMs - (st.liveLagMs || 0));
                const dt = nextEndMs - st.viewEndMs;
                st.viewEndMs = nextEndMs;
                st.viewStartMs = nextEndMs - span;
                if (st.axisPinnedRight) {
                  st.axisMs = st.viewEndMs;
                  st.axisRatio = 1.0;
                  st.liveLagMs = 0;
                } else {
                  const prevAxis = Number.isFinite(st.axisMs) && st.axisMs > 0 ? st.axisMs : (st.viewStartMs + (st.axisRatio || 0.5) * span);
                  st.axisMs = Math.max(st.viewStartMs, Math.min(st.viewEndMs, prevAxis + (Number.isFinite(dt) ? dt : 0)));
                }
              }
              clampMobileAxisToDataBounds(st);
            }
            if (msg.device_meta) {
              const idx = appState.devices.findIndex((d) => d.device_id === devId);
              if (idx >= 0) appState.devices[idx] = { ...appState.devices[idx], ...msg.device_meta };
              updateMobileDeviceStatusBar();
            }
            renderAllMobileCharts();
          }
        } catch { /* ignore */ }
      }
    }
  } catch { /* aborted */ }
}

mobileDeviceSelect.addEventListener("change", () => {
  appState.selectedDeviceId = mobileDeviceSelect.value;
  appState.userPickedDevice = true;
  updateMobileDeviceStatusBar();
  loadActiveDeviceSeriesAndStream();
});
mobileChartsResetBtn.addEventListener("click", () => loadActiveDeviceSeriesAndStream());
mobileDeviceWoBtn.addEventListener("click", () => openWorkOrderDialog(appState.selectedDeviceId, ""));
chatWoBtn.addEventListener("click", () => {
  openWorkOrderDialog(appState.activeArchive?.summary?.device_id || appState.selectedDeviceId, appState.currentTraceId);
});

/* ---------------- 8. 维修工单与指南 ---------------- */
function openWorkOrderDialog(deviceId, traceId) {
  mwoErrorEl.hidden = true;
  mwoResultBar.hidden = true;
  mwoDevice.value = deviceId || appState.devices[0]?.device_id || "";
  mwoTrace.value = traceId || "";
  mwoDialog.showModal();
}
closeMwoBtn.addEventListener("click", () => mwoDialog.close());

mwoForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  mwoErrorEl.hidden = true;
  const res = await apiFetch("/api/work-orders", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      device_id: mwoDevice.value.trim(),
      engineer: mwoEngineer.value.trim() || "手机端",
      work_type: mwoType.value,
      status: mwoStatus.value,
      fault_summary: mwoFault.value.trim(),
      actions_taken: mwoActions.value.trim(),
      parts_used: mwoParts.value.trim(),
      archive_trace_id: mwoTrace.value.trim(),
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    mwoErrorEl.textContent = err.detail || "保存失败";
    mwoErrorEl.hidden = false;
    return;
  }
  const wo = await res.json();
  mwoResultText.textContent = wo.work_order_id;
  mwoResultBar.hidden = false;
});

mwoCopyIdBtn.addEventListener("click", () => {
  const txt = mwoResultText.textContent.trim();
  if (navigator.clipboard && txt) navigator.clipboard.writeText(txt).catch(() => {});
});

async function openManualModal() {
  settingsDialog.close();
  manualDialog.showModal();
  if (appState.manualIndex.length === 0) {
    const res = await apiFetch("/api/manual");
    if (res.ok) {
      appState.manualIndex = await res.json();
      manualChaptersEl.replaceChildren(
        ...appState.manualIndex.map((ch) => {
          const b = el("button", "chip btn-xs", ch.short_title || ch.title);
          b.type = "button";
          b.dataset.chapter = String(ch.index);
          b.setAttribute("aria-pressed", String(ch.index === appState.manualChapter));
          b.addEventListener("click", () => loadManualChapter(ch.index));
          return b;
        })
      );
      loadManualChapter(1);
    }
  }
}
openManualBtn.addEventListener("click", openManualModal);
closeManualBtn.addEventListener("click", () => manualDialog.close());

async function loadManualChapter(index, sectionId = "") {
  appState.manualChapter = index;
  for (const b of manualChaptersEl.querySelectorAll("button[data-chapter]")) {
    b.setAttribute("aria-pressed", String(Number(b.dataset.chapter) === index));
  }
  let data = appState.manualCache.get(index);
  if (!data) {
    const res = await apiFetch(`/api/manual/chapters/${index}`);
    if (!res.ok) return;
    data = await res.json();
    appState.manualCache.set(index, data);
  }
  const frag = document.createDocumentFragment();
  frag.appendChild(el("h2", "", data.title));
  for (const blk of data.blocks || []) {
    if (blk.type === "h3") {
      const h = el("h3", "", blk.text);
      if (blk.id) h.id = blk.id;
      frag.appendChild(h);
    } else if (blk.type === "h4") frag.appendChild(el("h4", "", blk.text));
    else if (blk.type === "p") frag.appendChild(el("p", "", blk.text));
    else if (blk.type === "ul") {
      const ul = document.createElement("ul");
      (blk.items || []).forEach((it) => ul.appendChild(el("li", "", it)));
      frag.appendChild(ul);
    } else if (blk.type === "table") {
      const t = document.createElement("table");
      const th = document.createElement("thead");
      const hr = document.createElement("tr");
      (blk.headers || []).forEach((c) => hr.appendChild(el("th", "", c)));
      th.appendChild(hr);
      const tb = document.createElement("tbody");
      (blk.rows || []).forEach((r) => {
        const tr = document.createElement("tr");
        r.forEach((c) => tr.appendChild(el("td", "", c)));
        tb.appendChild(tr);
      });
      t.append(th, tb);
      frag.appendChild(t);
    }
  }
  manualReaderEl.replaceChildren(frag);
  if (sectionId) document.getElementById(sectionId)?.scrollIntoView({ behavior: "instant", block: "start" });
}

manualSearchInput.addEventListener("input", async () => {
  const q = manualSearchInput.value.trim();
  if (!q) { manualSearchHitsEl.hidden = true; return; }
  const res = await apiFetch(`/api/manual/search?q=${encodeURIComponent(q)}`);
  if (!res.ok) return;
  const hits = await res.json();
  manualSearchHitsEl.hidden = false;
  manualSearchHitsEl.replaceChildren(
    ...hits.map((hit) => {
      const li = document.createElement("li");
      const b = el("button", "history-trigger");
      b.type = "button";
      b.append(el("span", "history-headline", hit.section_title), el("span", "history-meta", hit.snippet));
      b.addEventListener("click", () => {
        manualSearchHitsEl.hidden = true;
        loadManualChapter(hit.chapter_index, hit.section_id);
      });
      li.appendChild(b);
      return li;
    })
  );
});

/* ---------------- 9. 扫码识别（精准 ROI + 多码选点）、设置与鉴权 ---------------- */
function resetQrOverlay() {
  qrLockState = { text: "", streak: 0, frozen: false };
  qrTargets.replaceChildren();
  qrFreezeCanvas.hidden = true;
  qrRescanBtn.hidden = true;
}

function stopQrScanner() {
  if (qrRafTimer) { clearTimeout(qrRafTimer); qrRafTimer = null; }
  if (qrStream) {
    qrStream.getTracks().forEach((t) => t.stop());
    qrStream = null;
  }
  qrVideo.srcObject = null;
  resetQrOverlay();
}

async function applyPairQrChoice(cls) {
  if (cls.kind !== "pair") {
    qrStatusEl.textContent = `${cls.label}，请点配对码`;
    return false;
  }
  stopQrScanner();
  if (qrScanDialog.open) qrScanDialog.close();
  if (cls.origin) authOriginInput.value = cls.origin;
  if (cls.key) authKeyInput.value = cls.key;
  if (!authDialog.open) authDialog.showModal();
  if (authKeyInput.value.trim()) {
    authForm.requestSubmit();
  }
  return true;
}

function canvasPointToStagePercent(cx, cy, srcW, srcH, stageEl) {
  const sw = Math.max(1, stageEl.clientWidth || 300);
  const sh = Math.max(1, stageEl.clientHeight || 300);
  const scale = Math.max(sw / srcW, sh / srcH);
  const drawW = srcW * scale;
  const drawH = srcH * scale;
  const offsetX = (drawW - sw) * 0.5;
  const offsetY = (drawH - sh) * 0.5;
  const x = cx * scale - offsetX;
  const y = cy * scale - offsetY;
  return {
    px: Math.max(10, Math.min(90, (x / sw) * 100)),
    py: Math.max(12, Math.min(88, (y / sh) * 100)),
  };
}

function renderQrTargetsOverlay(candidates, srcW, srcH) {
  qrTargets.replaceChildren(
    ...candidates.map((cand) => {
      const { px, py } = canvasPointToStagePercent(cand.cx, cand.cy, srcW, srcH, qrStage);
      const btn = el("button", `qr-target-btn${cand.cls.kind === "pair" ? "" : " is-nonpair"}`, cand.cls.label);
      btn.type = "button";
      btn.style.left = `${px.toFixed(1)}%`;
      btn.style.top = `${py.toFixed(1)}%`;
      btn.addEventListener("click", () => applyPairQrChoice(cand.cls));
      return btn;
    })
  );
}

async function detectAllQrCodes(canvas, ctx) {
  const w = canvas.width;
  const h = canvas.height;
  const found = [];
  const seenText = new Set();

  if ("BarcodeDetector" in window) {
    try {
      const detector = new window.BarcodeDetector({ formats: ["qr_code"] });
      const codes = await detector.detect(canvas);
      for (const c of codes || []) {
        const raw = String(c.rawValue || "").trim();
        if (!raw || seenText.has(raw)) continue;
        seenText.add(raw);
        const b = c.boundingBox || {};
        const cx = Number.isFinite(b.x) ? b.x + (b.width || 0) * 0.5 : w * 0.5;
        const cy = Number.isFinite(b.y) ? b.y + (b.height || 0) * 0.5 : h * 0.5;
        found.push({ raw, cx, cy, cls: classifyQrPayload(raw) });
      }
    } catch { /* fallback to jsQR */ }
  }

  if (found.length === 0 && typeof window.jsQR === "function") {
    // 1. Center reticle ROI pass first so nearby surrounding QRs cannot hijack auto-lock
    const roiX = Math.round(w * 0.2);
    const roiY = Math.round(h * 0.2);
    const roiW = Math.max(40, Math.round(w * 0.6));
    const roiH = Math.max(40, Math.round(h * 0.6));
    const roiImg = ctx.getImageData(roiX, roiY, roiW, roiH);
    const roiHit = window.jsQR(roiImg.data, roiW, roiH, { inversionAttempts: "attemptBoth" });
    if (roiHit?.data && !seenText.has(roiHit.data)) {
      seenText.add(roiHit.data);
      const loc = roiHit.location;
      const cx = loc ? roiX + (loc.topLeftCorner.x + loc.bottomRightCorner.x) * 0.5 : w * 0.5;
      const cy = loc ? roiY + (loc.topLeftCorner.y + loc.bottomRightCorner.y) * 0.5 : h * 0.5;
      found.push({ raw: roiHit.data, cx, cy, cls: classifyQrPayload(roiHit.data) });
    }

    // 2. Multi-pass masking scan across the full frame to surface multiple QRs for tap selection
    const workCanvas = document.createElement("canvas");
    workCanvas.width = w;
    workCanvas.height = h;
    const workCtx = workCanvas.getContext("2d", { willReadFrequently: true });
    workCtx.drawImage(canvas, 0, 0);
    for (let pass = 0; pass < 3; pass += 1) {
      const imgData = workCtx.getImageData(0, 0, w, h);
      const hit = window.jsQR(imgData.data, w, h, { inversionAttempts: "dontInvert" });
      if (!hit?.data) break;
      const loc = hit.location;
      const cx = loc ? (loc.topLeftCorner.x + loc.bottomRightCorner.x) * 0.5 : w * 0.5;
      const cy = loc ? (loc.topLeftCorner.y + loc.bottomRightCorner.y) * 0.5 : h * 0.5;
      if (!seenText.has(hit.data)) {
        seenText.add(hit.data);
        found.push({ raw: hit.data, cx, cy, cls: classifyQrPayload(hit.data) });
      }
      if (!loc) break;
      const xs = [loc.topLeftCorner.x, loc.topRightCorner.x, loc.bottomLeftCorner.x, loc.bottomRightCorner.x];
      const ys = [loc.topLeftCorner.y, loc.topRightCorner.y, loc.bottomLeftCorner.y, loc.bottomRightCorner.y];
      const minX = Math.max(0, Math.min(...xs) - 8);
      const minY = Math.max(0, Math.min(...ys) - 8);
      const maxX = Math.min(w, Math.max(...xs) + 8);
      const maxY = Math.min(h, Math.max(...ys) + 8);
      workCtx.fillStyle = "#ffffff";
      workCtx.fillRect(minX, minY, Math.max(12, maxX - minX), Math.max(12, maxY - minY));
    }
  }
  return found;
}

function freezeQrStage(srcCanvas, candidates) {
  qrLockState.frozen = true;
  qrFreezeCanvas.width = srcCanvas.width;
  qrFreezeCanvas.height = srcCanvas.height;
  qrFreezeCanvas.getContext("2d").drawImage(srcCanvas, 0, 0);
  qrFreezeCanvas.hidden = false;
  qrRescanBtn.hidden = false;
  renderQrTargetsOverlay(candidates, srcCanvas.width, srcCanvas.height);
}

async function scanVideoTick() {
  if (!qrScanDialog.open || !qrStream || qrLockState.frozen) return;
  if (qrVideo.readyState >= 2 && qrVideo.videoWidth > 0 && qrVideo.videoHeight > 0) {
    const w = Math.min(640, qrVideo.videoWidth);
    const h = Math.round((qrVideo.videoHeight / qrVideo.videoWidth) * w);
    qrCanvas.width = w;
    qrCanvas.height = h;
    const ctx = qrCanvas.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(qrVideo, 0, 0, w, h);

    const candidates = await detectAllQrCodes(qrCanvas, ctx);
    if (candidates.length === 0) {
      qrLockState.streak = 0;
      qrLockState.text = "";
      qrTargets.replaceChildren();
    } else {
      const enriched = candidates.map((cand) => {
        const { px, py } = canvasPointToStagePercent(cand.cx, cand.cy, w, h, qrStage);
        return { ...cand, inReticle: px >= 22 && px <= 78 && py >= 22 && py <= 78 };
      });
      const pairCodes = enriched.filter((c) => c.cls.kind === "pair");
      const pairInReticle = pairCodes.filter((c) => c.inReticle);

      renderQrTargetsOverlay(enriched, w, h);

      if (enriched.length >= 2 && pairCodes.length >= 1) {
        freezeQrStage(qrCanvas, enriched);
        qrStatusEl.textContent = "发现多个码，请点击配对码";
        return;
      }
      if (pairInReticle.length === 1 && pairCodes.length === 1) {
        const hit = pairInReticle[0];
        qrLockState.streak = qrLockState.text === hit.raw ? qrLockState.streak + 1 : 1;
        qrLockState.text = hit.raw;
        qrStatusEl.textContent = qrLockState.streak >= 2 ? "正在配对…" : "保持对准配对码…";
        if (qrLockState.streak >= 3) {
          await applyPairQrChoice(hit.cls);
          return;
        }
      } else if (pairCodes.length === 1) {
        qrLockState.streak = 0;
        qrStatusEl.textContent = "请将配对码移入框内或点击";
      } else {
        qrLockState.streak = 0;
        qrStatusEl.textContent = "非配对码，请对准配对二维码";
      }
    }
  }
  qrRafTimer = setTimeout(scanVideoTick, 120);
}

async function openQrScanner() {
  resetQrOverlay();
  qrStatusEl.textContent = "开启摄像头…";
  if (!qrScanDialog.open) qrScanDialog.showModal();
  if (!navigator.mediaDevices?.getUserMedia) {
    qrStatusEl.textContent = "请用相册选二维码";
    return;
  }
  try {
    qrStream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: { ideal: "environment" }, width: { ideal: 960 } },
      audio: false,
    });
    qrVideo.srcObject = qrStream;
    await qrVideo.play().catch(() => {});
    qrStatusEl.textContent = "框内对准配对码";
    scanVideoTick();
  } catch {
    qrStatusEl.textContent = "无相机权限，点相册选图";
  }
}

qrRescanBtn.addEventListener("click", () => {
  resetQrOverlay();
  qrStatusEl.textContent = "框内对准配对码";
  scanVideoTick();
});

qrScanDialog.addEventListener("close", stopQrScanner);
closeQrBtn.addEventListener("click", () => qrScanDialog.close());
authScanBtn.addEventListener("click", openQrScanner);
qrFileBtn.addEventListener("click", () => qrFileInput.click());

qrFileInput.addEventListener("change", () => {
  const file = qrFileInput.files?.[0];
  qrFileInput.value = "";
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {
    const img = new Image();
    img.onload = async () => {
      const scale = Math.min(1, 1024 / Math.max(img.width, img.height));
      const w = Math.max(1, Math.round(img.width * scale));
      const h = Math.max(1, Math.round(img.height * scale));
      qrCanvas.width = w;
      qrCanvas.height = h;
      const ctx = qrCanvas.getContext("2d", { willReadFrequently: true });
      ctx.drawImage(img, 0, 0, w, h);
      const candidates = await detectAllQrCodes(qrCanvas, ctx);
      if (candidates.length === 0) {
        qrStatusEl.textContent = "未识别到二维码";
        return;
      }
      const pairs = candidates.filter((c) => c.cls.kind === "pair");
      if (candidates.length === 1 && pairs.length === 1) {
        await applyPairQrChoice(pairs[0].cls);
        return;
      }
      freezeQrStage(qrCanvas, candidates);
      qrStatusEl.textContent = pairs.length ? "发现多个码，请点击配对码" : "未发现配对码";
    };
    img.src = String(reader.result || "");
  };
  reader.readAsDataURL(file);
});

function syncAppearanceBtns() {
  appearanceBtns.forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.appearance === themeState.mode)));
}
appearanceBtns.forEach((b) => {
  b.addEventListener("click", () => {
    themeState.mode = b.dataset.appearance || "light";
    persistTheme();
    applyGlobalTheme(themeState.mode);
    syncAppearanceBtns();
    renderAllMobileCharts();
  });
});
syncAppearanceBtns();

openSettingsBtn.addEventListener("click", async () => {
  settingsDialog.showModal();
  try {
    const res = await apiFetch("/api/health");
    if (!res.ok) return;
    const h = await res.json();
    serverLanUrl = h.lan_url || window.location.origin;
    appState.dataSourceMode = h.data_source_mode || appState.dataSourceMode;
    appState.defaultWindowMinutes = Number(h.default_window_minutes || appState.defaultWindowMinutes);
    syncHeader();
    const pairs = [
      ["版本", `v${h.version || "0.28.0"}`],
      ["数据源", h.data_source_mode === "SIMULATOR" ? "测试" : "真实"],
      ["设备数", String(h.device_count ?? 0)],
      ["测点数", String(h.live_scada_points ?? 0)],
    ];
    healthKv.replaceChildren(
      ...pairs.map(([k, v]) => {
        const d = el("div", "kv-item");
        d.append(el("span", "", k), el("strong", "num", v));
        return d;
      })
    );
  } catch { /* ignore */ }
});
closeSettingsBtn.addEventListener("click", () => settingsDialog.close());

copyPairBtn.addEventListener("click", () => {
  const url = `${serverLanUrl || window.location.origin}/#k=${encodeURIComponent(lanState.key || "")}`;
  navigator.clipboard?.writeText(url).catch(() => {});
});
switchKeyBtn.addEventListener("click", () => {
  settingsDialog.close();
  promptAuthDialog();
});

function promptAuthDialog(msg = "") {
  if (historyDrawer.open) historyDrawer.close();
  authErrorEl.textContent = msg;
  authErrorEl.hidden = !msg;
  if (!authOriginInput.value.trim() && lanState.lastOrigin) {
    authOriginInput.value = lanState.lastOrigin;
  }
  if (!authDialog.open) authDialog.showModal();
}
closeAuthBtn.addEventListener("click", () => authDialog.close());

authForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  authErrorEl.hidden = true;
  const parsedFromKey = parsePairingPayload(authKeyInput.value);
  const candidateKey = parsedFromKey.key;
  const explicitOrigin = normalizeOriginInput(authOriginInput.value) || parsedFromKey.origin;
  if (!candidateKey) {
    authErrorEl.textContent = "请输入密钥或扫码";
    authErrorEl.hidden = false;
    return;
  }

  authSubmitBtn.disabled = true;
  authSubmitBtn.textContent = "连接中…";
  try {
    const base = await resolveLanBaseUrl(candidateKey, explicitOrigin);
    if (isNativeAndroid() && !base) {
      authErrorEl.textContent = "未找到服务，请扫码或填地址";
      authErrorEl.hidden = false;
      return;
    }
    const res = await fetchWithTimeout(`${base}/api/lan/auth`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-PHM-Device": getDeviceHeaderId() },
      credentials: "include",
      body: JSON.stringify({ key: candidateKey }),
    }, 3500);
    if (!res.ok) {
      authErrorEl.textContent = "密钥错误";
      authErrorEl.hidden = false;
      return;
    }
    const data = await res.json();
    lanState.key = candidateKey;
    if (base) lanState.lastOrigin = base;
    persistLan();
    serverLanUrl = data.lan_url || base || window.location.origin;
    isAuthenticated = true;
    authDialog.close();
    syncHeader();
    await bootstrapAuthorized();
  } catch {
    authErrorEl.textContent = "连接超时，请检查地址或扫码";
    authErrorEl.hidden = false;
  } finally {
    authSubmitBtn.disabled = false;
    authSubmitBtn.textContent = "连接";
  }
});

async function refreshDevicesAndHealth() {
  try {
    const [hRes, dRes] = await Promise.all([apiFetch("/api/health"), apiFetch("/api/scada/devices")]);
    if (hRes.ok) {
      const h = await hRes.json();
      serverLanUrl = h.lan_url || serverLanUrl;
      appState.dataSourceMode = h.data_source_mode || "REAL";
      appState.defaultWindowMinutes = Number(h.default_window_minutes || 15);
    }
    if (dRes.ok) {
      appState.devices = await dRes.json();
      populateMobileDeviceSelectors();
    }
    syncHeader();
  } catch { /* ignore */ }
}

async function bootstrapAuthorized() {
  await Promise.all([refreshDevicesAndHealth(), fetchArchives(), refreshAlerts({ force: true })]);
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = setInterval(() => {
    refreshAlerts();
    refreshDevicesAndHealth();
  }, 3000);
}

async function initSession() {
  syncHeader();
  if (isNativeAndroid() && !lanState.key) {
    promptAuthDialog();
    return;
  }
  const base = await resolveLanBaseUrl();
  if (lanState.key && (!isNativeAndroid() || base)) {
    try {
      const res = await fetchWithTimeout(`${base}/api/lan/auth`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-PHM-Device": getDeviceHeaderId() },
        credentials: "include",
        body: JSON.stringify({ key: lanState.key }),
      }, 2500);
      if (res.ok) {
        const info = await res.json();
        serverLanUrl = info.lan_url || window.location.origin;
        isAuthenticated = true;
        await bootstrapAuthorized();
        return;
      }
    } catch { /* fallback to cookie */ }
  }
  if (!isNativeAndroid() || base) {
    try {
      const res = await apiFetch("/api/health");
      if (res.ok) {
        const info = await res.json();
        serverLanUrl = info.lan_url || window.location.origin;
        isAuthenticated = true;
        await bootstrapAuthorized();
        return;
      }
    } catch { /* prompt auth */ }
  }
  promptAuthDialog();
}

window.__phmHandleBack = () => {
  if (mobileChartContextMenu && !mobileChartContextMenu.hidden) { hideMobileChartContextMenu(); return true; }
  if (imagePreviewDialog.open) { imagePreviewDialog.close(); return true; }
  if (qrScanDialog.open) { qrScanDialog.close(); return true; }
  if (dangerDialog.open) { dangerDialog.close(); return true; }
  if (mcmDialog.open) { appState.activeMetricsKey = ""; mcmDialog.close(); return true; }
  if (reportDialog.open) { reportDialog.close(); return true; }
  if (mwoDialog.open) { mwoDialog.close(); return true; }
  if (manualDialog.open) { manualDialog.close(); return true; }
  if (settingsDialog.open) { settingsDialog.close(); return true; }
  if (authDialog.open) { authDialog.close(); return true; }
  if (historyDrawer.open) { closeHistoryDrawer(); return true; }
  if (appState.activeView !== "assistant") { switchView("assistant"); return true; }
  return false;
};

window.addEventListener("hashchange", () => {
  consumeHashPairingKey();
  if (lanState.key && !isAuthenticated) {
    initSession();
  }
});

restoreComposerDraft();
initSession();
