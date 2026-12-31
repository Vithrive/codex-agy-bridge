type Messages = typeof import("./locales/zh.json");
type Key = keyof Messages;
type Values = Record<string, string | number>;

declare const PANEL_LOCALES: Record<string, Messages>;

const catalogs = new Map(Object.entries(PANEL_LOCALES));
const fallback = PANEL_LOCALES.zh;

let current = [...catalogs.values()].find(({ tag }) => tag === document.documentElement.lang)
  ?? fallback;

export function applyLanguage(code?: string): void {
  if (code) {
    current = catalogs.get(code) ?? fallback;
  }

  document.documentElement.lang = current.tag;
  document.title = current.documentTitle;
}

export function text(key: Key, values: Values = {}): string {
  return current[key].replace(/\{(\w+)\}/g, (token, name) => String(values[name] ?? token));
}

export function bindLanguagePicker(select: HTMLSelectElement, onChange: (code: string) => void): void {
  for (const [code, messages] of catalogs) {
    const option = new Option(messages.nativeName, code);

    option.lang = messages.tag;
    option.selected = messages === current;
    select.add(option);
  }

  select.addEventListener("change", () => onChange(select.value));
}
