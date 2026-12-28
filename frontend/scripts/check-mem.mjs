// Saisie de la mémoire en Go / Mo : `node --experimental-strip-types --test scripts/check-mem.mjs`.
import { test } from "node:test";
import assert from "node:assert/strict";
import { BAD_MEM, fromMio, toMio } from "../src/lib/memunit.ts";

test("virgule et point en Go donnent des Mio entiers", () => {
  for (const t of ["1,5", "1.5", " 1,50 "]) assert.equal(toMio(t, "go"), "1536");
  assert.equal(toMio("2", "go"), "2048");
  assert.equal(toMio(",5", "go"), "512");
  assert.equal(toMio("1,3", "go"), "1331");
});

test("saisie illisible refusée, vide conservé vide", () => {
  for (const t of ["abc", "-1", "1e3", "1,5,2", "1 024", ",", "0,0001"]) assert.equal(toMio(t, "go"), BAD_MEM, t);
  assert.equal(toMio("1,5", "mo"), BAD_MEM);
  assert.equal(toMio("", "go"), "");
  assert.ok(Number.isNaN(Number(BAD_MEM)));
});

test("toute valeur existante s'affiche exactement et revient identique", () => {
  for (const unit of ["go", "mo"]) for (const comma of [true, false])
    for (const mio of [0, 1, 16, 17, 512, 1000, 1024, 1500, 1536, 4095, 4097, 1048577, 4194303, 4194304])
      assert.equal(toMio(fromMio(String(mio), unit, comma), unit), String(mio), `${mio} ${unit}`);
  assert.equal(fromMio("1500", "go", true), "1,46484375");
  assert.equal(fromMio("1536", "go", false), "1.5");
});
