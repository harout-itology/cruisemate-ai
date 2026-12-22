"use strict";

/* ==========================================================================
   PAGE LANGUAGE. The texts live in locales/, one JSON file per language:
     locales/languages.json   the languages, the default, names kept as they are
     locales/en.json, ru.json  every text, by key
   A visitor's first page is in their browser's language when we have it, else the
   default; once they use the switcher, their choice is kept.
   To add a language: copy en.json to <code>.json, translate the values (never
   the keys), and add the language to languages.json. No code changes.
   `make test` checks every language has every text (i18n.test.mjs).

   index.html marks its texts with:
     data-i18n="key"                 the element's text
     data-i18n-attr="attr:key;..."   attributes (placeholder, aria-label...)
     data-i18n-ask="key"             the question an example button asks
   and keeps the default language's text, for search engines and for visitors
   without JavaScript. Emma answers in the language of the question, so each
   language's example questions are written in it.
   ========================================================================== */

const i18n = (() => {
  const saved = {
    get() { try { return localStorage.getItem("lang"); } catch { return null; } },
    set(value) { try { localStorage.setItem("lang", value); } catch { /* private mode */ } },
  };
  const packs = {};
  let languages = {}, fallback = "en", lang = "en";

  /** The first of the visitor's browser languages the page has ("ru-RU" is "ru"). */
  const deviceLanguage = () => (navigator.languages ?? [navigator.language])
    .map((tag) => tag.toLowerCase().split("-")[0])
    .find((code) => languages[code]);

  const load = async (code) => {
    if (!packs[code]) packs[code] = await (await fetch(`locales/${code}.json`)).json();
  };
  // Starts while the page is still loading; app.js waits for it.
  const ready = (async () => {
    const registry = await (await fetch("locales/languages.json")).json();
    languages = registry.languages;
    fallback = registry.default;
    lang = languages[saved.get()] ? saved.get() : deviceLanguage() ?? fallback;
    await Promise.all([...new Set([fallback, lang])].map(load));
  })();

  /** The text for `key` in the page's language, with {name} filled from `vars`.
      A missing text falls back to the default language and is reported. */
  function t(key, vars = {}) {
    let value = packs[lang]?.[key];
    if (value === undefined) {
      console.warn(`i18n: no "${key}" in ${lang}`);
      value = packs[fallback]?.[key] ?? `⟦${key}⟧`;
    }
    return typeof value === "string" ? value.replace(/\{(\w+)\}/g, (_, name) => vars[name] ?? "") : value;
  }

  /** Puts the page's language on everything index.html marks. */
  function apply(scope = document) {
    document.documentElement.lang = languages[lang]?.html ?? lang;
    document.documentElement.dir = languages[lang]?.dir ?? "ltr"; // Arabic reads right to left
    document.title = t("page.title");
    for (const node of scope.querySelectorAll("[data-i18n]")) node.textContent = t(node.dataset.i18n);
    for (const node of scope.querySelectorAll("[data-i18n-ask]")) node.dataset.ask = t(node.dataset.i18nAsk);
    for (const node of scope.querySelectorAll("[data-i18n-attr]")) {
      for (const pair of node.dataset.i18nAttr.split(";")) {
        const [attr, key] = pair.split(":");
        node.setAttribute(attr, t(key));
      }
    }
  }

  return {
    t, apply, ready,
    get lang() { return lang; },
    /** { code: { name, short, html, script } }, in the order languages.json lists them. */
    get languages() { return languages; },
    async set(next) {
      if (!languages[next]) return;
      await load(next);
      lang = next;
      saved.set(next);
    },
  };
})();
const t = i18n.t;
