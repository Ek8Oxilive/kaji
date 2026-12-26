/** Tests sans réseau de la saisie noVNC, du manifeste et du secours hors ligne. */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import { stroke, special } from "../src/lib/vncKeys.ts";

const asset = name => readFileSync(new URL("../public/" + name, import.meta.url));

test("AZERTY physique, caractères composés et repli Unicode", () => {
  function sequence(key, fr = true) {
    const events = [];
    stroke((...args) => events.push(args), key, fr, false, false);
    return events;
  }
  assert.deepEqual(sequence("a"), [[97, "KeyQ"]]);
  assert.deepEqual(sequence("é"), [[233, "Digit2"]]);
  assert.deepEqual(sequence("à"), [[224, "Digit0"]]);
  assert.deepEqual(sequence("A"), [[0xffe1, "ShiftLeft", true], [65, "KeyQ"], [0xffe1, "ShiftLeft", false]]);
  assert.deepEqual(sequence("@"), [[0xfe03, "AltRight", true], [64, "Digit0"], [0xfe03, "AltRight", false]]);
  assert.deepEqual(sequence("é", false), [[233, "Unidentified"]]);
  assert.deepEqual(sequence("€"), [[0x010020ac, "Unidentified"]]);
  assert.deepEqual(sequence("Process"), []);
  assert.deepEqual(sequence("Unidentified"), []);
  for (const [key, sym] of Object.entries(special)) assert.deepEqual(sequence(key), [[sym, key]]);
});

test("Ctrl et Alt ne restent pas verrouillés, même si la touche échoue", () => {
  const calls = [];
  assert.throws(() => stroke((sym, code, down) => {
    calls.push([code, down]);
    if (sym === 0xff09) throw new Error("test");
  }, "Tab", true, true, true));
  assert.deepEqual(calls, [["ControlLeft", true], ["AltLeft", true], ["Tab", undefined],
    ["AltLeft", false], ["ControlLeft", false]]);
});

test("icône Apple à la racine et PNG du manifeste autonome", () => {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  assert.match(html, /<link rel="apple-touch-icon" sizes="180x180" href="\/apple-touch-icon\.png"\s*\/>/);
  const manifest = JSON.parse(asset("manifest.webmanifest"));
  assert.equal(manifest.display, "standalone");
  assert.equal(manifest.scope, "/");
  assert.equal(manifest.start_url, "/");
  assert.ok(manifest.icons.some(i => i.purpose === "maskable"));
  for (const size of [192, 512]) assert.ok(manifest.icons.some(i => i.sizes === size + "x" + size && i.purpose === "any"));
  for (const icon of [...manifest.icons, { src: "/apple-touch-icon.png", sizes: "180x180", type: "image/png" }]) {
    const png = asset(icon.src.slice(1));
    assert.equal(icon.type, "image/png");
    assert.equal(png.toString("ascii", 1, 4), "PNG");
    assert.equal(png.readUInt32BE(16) + "x" + png.readUInt32BE(20), icon.sizes);
  }
});

test("seule la navigation racine reçoit un secours neutre, sans cache ni synchronisation", async () => {
  const origin = "https://demo.invalid";
  let handle, calls = 0;
  const self = { location: { origin }, navigator: { language: "fr" },
    addEventListener(name, fn) { assert.equal(name, "fetch"); handle = fn; } };
  vm.runInNewContext(asset("sw.js").toString(), {
    self, URL, Response, fetch: async () => { calls++; throw new Error("offline"); },
  });
  const simulate = (path, method = "GET", mode = "navigate") => {
    let result;
    handle({ request: { url: new URL(path, origin).href, mode, method }, respondWith(p) { result = p; } });
    return result;
  };
  for (const path of ["/api/auth/me", "/api/console/test", "/api/connections/1/events", "/apple-touch-icon.png", "/?sso=test", "https://other.invalid/"]) {
    assert.equal(simulate(path), undefined);
  }
  for (const method of ["POST", "PUT", "PATCH", "DELETE"]) assert.equal(simulate("/", method), undefined);
  assert.equal(simulate("/", "GET", "cors"), undefined);
  assert.equal(calls, 0);
  const response = await simulate("/");
  assert.equal(response.status, 503);
  assert.equal(response.headers.get("Cache-Control"), "no-store");
  assert.match(await response.text(), /Réessayer/);
  assert.equal(calls, 1);
});
