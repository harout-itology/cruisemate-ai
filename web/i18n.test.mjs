// Checks every language in locales/ is complete: `node --test web/i18n.test.mjs` (make test).
import assert from "node:assert/strict";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { test } from "node:test";

const here = (name) => new URL(name, import.meta.url);
const json = (name) => JSON.parse(readFileSync(here(name), "utf8"));
const registry = json("locales/languages.json");
const codes = Object.keys(registry.languages);
const source = json(`locales/${registry.default}.json`);
const html = readFileSync(here("index.html"), "utf8");
const app = readFileSync(here("app.js"), "utf8");
const keep = registry.keepAsIs;
const same = new Set(registry.sameInEveryLanguage);

const placeholders = (text) => [...text.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();
const decode = (text) => text.replace(/&nbsp;/g, " ").replace(/&amp;/g, "&").replace(/&quot;/g, '"');

test("every listed language has a file, and every file is listed", () => {
  assert.ok(codes.includes(registry.default), "the default language is listed");
  const files = readdirSync(here("locales/")).filter((f) => f !== "languages.json").map((f) => f.replace(/\.json$/, ""));
  assert.deepEqual(files.sort(), [...codes].sort());
  for (const code of codes) {
    const { name, short, html: tag, script } = registry.languages[code];
    assert.ok(name && short && tag && script, `${code} needs name, short, html and script`);
    assert.ok(existsSync(here(`locales/${code}.json`)), code);
  }
});

for (const code of codes.filter((c) => c !== registry.default)) {
  const pack = json(`locales/${code}.json`);
  const script = new RegExp(`\\p{Script=${registry.languages[code].script}}`, "u");

  test(`${code} has exactly the default language's keys`, () => {
    assert.deepEqual(Object.keys(pack).sort(), Object.keys(source).sort());
  });

  test(`${code} texts are filled in, translated, and keep their {placeholders}`, () => {
    for (const [key, original] of Object.entries(source)) {
      const value = pack[key];
      if (Array.isArray(original)) {
        assert.ok(Array.isArray(value) && value.length === original.length, `${key}: ${original.length} items`);
        continue;
      }
      assert.ok(typeof value === "string" && value.trim(), `${key} is empty`);
      assert.deepEqual(placeholders(value), placeholders(original), `${key} placeholders`);
      if (!same.has(key)) assert.notEqual(value, original, `${key} is not translated`);
    }
  });

  test(`${code} texts are written in its own script`, () => {
    for (const [key, value] of Object.entries(pack)) {
      for (const text of [value].flat()) {
        let rest = text.replace(/\{\w+\}/g, "");
        for (const name of keep) rest = rest.replaceAll(name, "");
        const letters = [...rest].filter((c) => /\p{L}/u.test(c));
        const own = letters.filter((c) => script.test(c));
        assert.ok(own.length >= letters.length / 2, `${key}: "${text}" is mostly not in ${registry.languages[code].script}`);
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

test("the FAQ for search engines matches the Cruise basics cards word for word", () => {
  const graph = JSON.parse(html.match(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/)[1])["@graph"];
  const faq = graph.find((node) => node["@type"] === "FAQPage").mainEntity
    .map((q) => [q.name, q.acceptedAnswer.text]);
  const cards = [...html.matchAll(/data-i18n="(basics\.\w+)\.q"/g)].map((m) => [source[`${m[1]}.q`], source[`${m[1]}.a`]]);
  assert.deepEqual(faq, cards);
});
