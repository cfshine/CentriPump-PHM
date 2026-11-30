/*
 * CentriPump-PHM 工业中性外观控制（仅支持浅色 / 深色 / 跟随系统）
 */

const INDUSTRIAL_THEMES = {
  light: {
    canvas: "#f5f6f8",
    surface: "#ffffff",
    ink: "#1b1f24",
    muted: "#656d76",
    accent: "#2b547e",
    "accent-soft": "#e6eef6",
    coral: "#c93b2b",
    input: "#eceef2",
    line: "rgba(27, 31, 36, 0.11)",
    glass: "rgba(245, 246, 248, 0.90)",
  },
  dark: {
    canvas: "#121417",
    surface: "#1b1f24",
    ink: "#e6e8eb",
    muted: "#98a1ab",
    accent: "#6ba3d6",
    "accent-soft": "#22303e",
    coral: "#e56455",
    input: "#232830",
    line: "rgba(255, 255, 255, 0.10)",
    glass: "rgba(18, 20, 23, 0.92)",
  },
};

export function resolveAppearance(mode = "light") {
  if (mode !== "system") return mode === "dark" ? "dark" : "light";
  return typeof matchMedia !== "undefined" && matchMedia("(prefers-color-scheme: dark)").matches
    ? "dark"
    : "light";
}

/** 原子切换浅色/深色外观变量，并同步安卓原生系统栏 */
export function applyGlobalTheme(modeOrId = "light", maybeMode) {
  const mode = maybeMode !== undefined ? maybeMode : modeOrId;
  const normalizedMode = ["light", "dark", "system"].includes(mode) ? mode : "light";
  const resolved = resolveAppearance(normalizedMode);
  const dark = resolved === "dark";
  const vars = INDUSTRIAL_THEMES[resolved];
  const root = document.documentElement;

  root.dataset.theme = resolved;
  root.dataset.appearance = normalizedMode;
  delete root.dataset.palette;

  for (const [name, value] of Object.entries(vars)) {
    root.style.setProperty(`--${name}`, value);
  }
  root.style.colorScheme = resolved;
  root.style.background = vars.canvas;
  root.style.color = vars.ink;

  if (
    typeof window !== "undefined" &&
    window.CentriPumpNative &&
    typeof window.CentriPumpNative.syncSystemBars === "function"
  ) {
    try {
      window.CentriPumpNative.syncSystemBars(vars.canvas, dark);
    } catch {
      /* 原生桥异常时忽略 */
    }
  }
  return vars;
}
