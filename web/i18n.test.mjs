// Checks the page's two languages stay complete: run with `node --test web/`.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const here = (name) => new URL(name, import.meta.url);
const { PACKS, LANGS, DEFAULT_LANG } = vm.runInNewContext(
  `${readFileSync(here("i18n.js"), "utf8")}\n;({ PACKS, LANGS, DEFAULT_LANG })`, { console });
const html = readFileSync(here("index.html"), "utf8");
const app = readFileSync(here("app.js"), "utf8");
const source = PACKS[DEFAULT_LANG];
const others = Object.keys(LANGS).filter((code) => code !== DEFAULT_LANG);

// Names kept as they are in every language, and texts that are the same on purpose.
const KEEP = ["CruiseMate AI", "CruiseMate", "Harout", "Shift", "Enter"];
const SAME = new Set(["ask.hint"]);
const SCRIPT = { ru: /\p{Script=Cyrillic}/u };

const placeholders = (text) => [...text.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();
const decode = (text) => text.replace(/&nbsp;/g, " ").replace(/&amp;/g, "&").replace(/&quot;/g, '"');

test("every language has a pack, and every pack a language", () => {
  assert.deepEqual(Object.keys(PACKS).sort(), Object.keys(LANGS).sort());
  assert.ok(others.length > 0, "only the default language: nothing to check");
});

for (const code of others) {
  const pack = PACKS[code];

  test(`${code} has exactly the default language's keys`, () => {
    assert.deepEqual(Object.keys(pack).sort(), Object.keys(source).sort());
  });

  test(`${code} texts are filled in, translated, and keep their {placeholders}`, () => {
    for (const [key, english] of Object.entries(source)) {
      const value = pack[key];
      if (Array.isArray(english)) {
        assert.ok(Array.isArray(value) && value.length === english.length, `${key}: ${english.length} items`);
        continue;
      }
      assert.ok(typeof value === "string" && value.trim(), `${key} is empty`);
      assert.deepEqual(placeholders(value), placeholders(english), `${key} placeholders`);
      if (!SAME.has(key)) assert.notEqual(value, english, `${key} is not translated`);
    }
  });

  test(`${code} texts are written in its own script`, () => {
    for (const [key, value] of Object.entries(pack)) {
      for (const text of [value].flat()) {
        let rest = text.replace(/\{\w+\}/g, "");
        for (const name of KEEP) rest = rest.replaceAll(name, "");
        const letters = [...rest].filter((c) => /\p{L}/u.test(c));
        const own = letters.filter((c) => SCRIPT[code].test(c));
        assert.ok(own.length >= letters.length / 2, `${key}: "${text}" is mostly not in the ${code} script`);
      }
    }
  });
}

test("index.html shows the default language's texts and marks only known keys", () => {
  const marked = [...html.matchAll(/<(\w+)([^>]*\bdata-i18n="([^"]+)"[^>]*)>([^<]*)</g)];
  assert.ok(marked.length > 20, "found the marked texts");
  for (const [, , , key, text] of marked) assert.equal(decode(text), source[key], key);

  for (const [, attrs] of html.matchAll(/<\w+([^>]*\bdata-i18n-attr="[^"]+"[^>]*)>/g)) {
    for (const pair of attrs.match(/data-i18n-attr="([^"]+)"/)[1].split(";")) {
      const [attr, key] = pair.split(":");
      assert.equal(decode(attrs.match(new RegExp(`\\s${attr}="([^"]*)"`))[1]), source[key], key);
    }
  }
  for (const [, attrs] of html.matchAll(/<\w+([^>]*\bdata-i18n-ask="[^"]+"[^>]*)>/g)) {
    const key = attrs.match(/data-i18n-ask="([^"]+)"/)[1];
    assert.equal(decode(attrs.match(/data-ask="([^"]*)"/)[1]), source[key], key);
  }
});

test("index.html's <title> is the default language's", () => {
  assert.equal(decode(html.match(/<title>([^<]*)<\/title>/)[1]), source["page.title"]);
});

test("every key app.js asks for exists", () => {
  const keys = [...app.matchAll(/\bt\("([^"]+)"/g), ...app.matchAll(/"((?:refused|theme|links|feedback|ask)\.[\w.]+)"/g)]
    .map((m) => m[1]);
  assert.ok(keys.length > 20, "found app.js's keys");
  for (const key of keys) assert.ok(key in source, key);
});
