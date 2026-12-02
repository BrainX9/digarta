import i18n from "i18next";
import LanguageDetector from "i18next-browser-languagedetector";
import { initReactI18next } from "react-i18next";

import de from "@/locales/de.json";
import en from "@/locales/en.json";

export const SUPPORTED_LANGUAGES = ["de", "en"] as const;
export type Language = (typeof SUPPORTED_LANGUAGES)[number];
export const LANGUAGE_STORAGE_KEY = "digarta.language";

export const resources = { de: { translation: de }, en: { translation: en } } as const;

/** Browser language first, English as fallback; an explicit choice is kept in localStorage. */
export async function initI18n(): Promise<typeof i18n> {
  if (!i18n.isInitialized) {
    i18n.on("languageChanged", (language) => {
      document.documentElement.lang = language;
    });
    await i18n
      .use(LanguageDetector)
      .use(initReactI18next)
      .init({
        resources,
        supportedLngs: SUPPORTED_LANGUAGES,
        fallbackLng: "en",
        load: "languageOnly",
        nonExplicitSupportedLngs: true,
        interpolation: { escapeValue: false }, // React escapes output
        detection: {
          order: ["localStorage", "navigator"],
          lookupLocalStorage: LANGUAGE_STORAGE_KEY,
          caches: ["localStorage"],
        },
      });
  }
  return i18n;
}

export function currentLanguage(): Language {
  const language = i18n.resolvedLanguage;
  return language === "de" ? "de" : "en";
}

export default i18n;
