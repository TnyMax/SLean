const STORAGE_KEY = "n2l_settings";

export interface AppSettings {
  model: string;
  customModel: string;
  useCustomModel: boolean;
  apiKey: string;
  preamble: string;
}

const DEFAULTS: AppSettings = {
  model: "openrouter/google/gemini-3-flash-preview",
  customModel: "",
  useCustomModel: false,
  apiKey: "",
  preamble: "",
};

export function loadSettings(): AppSettings {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return { ...DEFAULTS };
    return { ...DEFAULTS, ...JSON.parse(raw) };
  } catch {
    return { ...DEFAULTS };
  }
}

export function saveSettings(settings: AppSettings): void {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(settings));
}

export function getEffectiveModel(settings: AppSettings): string {
  return settings.useCustomModel ? settings.customModel : settings.model;
}

/** The model settings each LLM-backed request sends to the server. */
export function llmConfig(): { model?: string; api_key?: string } {
  const settings = loadSettings();
  return {
    model: getEffectiveModel(settings) || undefined,
    api_key: settings.apiKey || undefined,
  };
}
