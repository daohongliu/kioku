// Tests for choosing the server (www/server.js). Run with `npm test`.
import assert from "node:assert/strict";
import { test } from "node:test";
import { checkServer, displayAddress, isLocalAddress, normalizeAddress } from "../www/server.js";

test("an address without a scheme means https", () => {
  assert.equal(normalizeAddress("kioku.example.com"), "https://kioku.example.com/");
  assert.equal(normalizeAddress("  Kioku.Example.com/ "), "https://kioku.example.com/");
});

test("an address keeps its scheme and port", () => {
  assert.equal(normalizeAddress("http://192.168.1.20:8000"), "http://192.168.1.20:8000/");
  assert.equal(normalizeAddress("https://kioku.example.com:443/"), "https://kioku.example.com/");
});

test("addresses that can't work are refused with a reason", () => {
  assert.throws(() => normalizeAddress(""), /Enter/);
  assert.throws(() => normalizeAddress("ftp://kioku.example.com"), /https/);
  assert.throws(() => normalizeAddress("https://me:secret@kioku.example.com"), /password/);
  assert.throws(() => normalizeAddress("https://example.com/kioku"), /root/);
  assert.throws(() => normalizeAddress("https://exa mple.com"), /web address/);
});

test("local addresses are recognised", () => {
  assert.ok(isLocalAddress("http://192.168.1.20:8000/"));
  assert.ok(isLocalAddress("http://kioku.local/"));
  assert.ok(isLocalAddress("http://100.101.102.103/"));
  assert.ok(!isLocalAddress("https://kioku.example.com/"));
});

test("addresses are shown as people write them", () => {
  assert.equal(displayAddress("https://kioku.example.com/"), "kioku.example.com");
  assert.equal(displayAddress("http://192.168.1.20:8000/"), "http://192.168.1.20:8000");
});

const manifest = { name: "Kioku", short_name: "Kioku" };

test("a Kioku server passes the check, with its manifest parsed or not", async () => {
  const urls = [];
  const get = async (url) => (urls.push(url), { status: 200, data: manifest });
  assert.deepEqual(await checkServer("https://kioku.example.com/", get), { ok: true });
  assert.deepEqual(urls, ["https://kioku.example.com/manifest.webmanifest"]);
  const getText = async () => ({ status: 200, data: JSON.stringify(manifest) });
  assert.deepEqual(await checkServer("https://kioku.example.com/", getText), { ok: true });
});

test("another server, or none, fails the check with a reason", async () => {
  const other = await checkServer("https://example.com/", async () => ({ status: 404, data: "Not found" }));
  assert.equal(other.ok, false);
  assert.match(other.reason, /doesn't look like a Kioku server/);
  const notKioku = await checkServer("https://example.com/", async () => ({ status: 200, data: { name: "Other" } }));
  assert.equal(notKioku.ok, false);
  const offline = await checkServer("https://kioku.example.com/", async () => {
    throw new Error("offline");
  });
  assert.equal(offline.ok, false);
  assert.match(offline.reason, /Couldn't reach kioku\.example\.com/);
});
