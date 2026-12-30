// Verified in-app updates (#520): the checks in src/updates.js and the signing script that pairs
// with them. Keys are generated per test; nothing here uses the real release key.

const test = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const yaml = require("js-yaml");
const updates = require("../../src/updates");
const signing = require("../../scripts/update-signing");

const DIGEST_A = crypto.createHash("sha512").update("installer A").digest("base64");
const DIGEST_B = crypto.createHash("sha512").update("installer B").digest("base64");

// Shaped like a published latest-linux.yml.
function manifestText(version = "0.32.0") {
  return [
    `version: ${version}`,
    "files:",
    `  - url: scryme-${version}.AppImage`,
    `    sha512: ${DIGEST_A}`,
    "    size: 223059682",
    "    blockMapSize: 233206",
    `  - url: scryme-${version}-amd64.deb`,
    `    sha512: ${DIGEST_B}`,
    "    size: 178579392",
    `path: scryme-${version}.AppImage`,
    `sha512: ${DIGEST_A}`,
    "releaseDate: '2026-12-30T00:18:43.822Z'",
    "",
  ].join("\n");
}

function keyPair() {
  const { privateKey } = crypto.generateKeyPairSync("ed25519");
  return { privateKey, publicKey: signing.rawPublicKey(privateKey) };
}

function signed(name = "latest-linux.yml", version = "0.32.0", pair = keyPair()) {
  const manifestBytes = Buffer.from(manifestText(version));
  return {
    name,
    manifestBytes,
    signatureText: `${updates.signManifest(name, manifestBytes, pair.privateKey)}\n`,
    keys: [pair.publicKey],
    pair,
  };
}

function verify(s, overrides = {}) {
  return updates.verifyManifest({
    name: s.name,
    manifestBytes: s.manifestBytes,
    signatureText: s.signatureText,
    keys: s.keys,
    offeredVersion: "0.32.0",
    currentVersion: "0.31.2",
    parseYaml: yaml.load,
    ...overrides,
  });
}

function tmpDir(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "scryme-updates-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  return dir;
}

test("the pinned release keys are well-formed Ed25519 public keys", () => {
  assert.ok(updates.UPDATE_PUBLIC_KEYS.length >= 1, "at least one key is pinned");
  for (const key of updates.UPDATE_PUBLIC_KEYS) {
    assert.equal(Buffer.from(key, "base64").length, 32, key);
    assert.equal(updates.publicKeyFrom(key).asymmetricKeyType, "ed25519");
  }
  assert.throws(() => updates.publicKeyFrom("dG9vIHNob3J0"), /32 bytes/);
});

test("versions compare as plain x.y.z and nothing else counts as newer", () => {
  assert.equal(updates.isNewerVersion("0.32.0", "0.31.2"), true);
  assert.equal(updates.isNewerVersion("0.31.10", "0.31.9"), true);
  assert.equal(updates.isNewerVersion("1.0.0", "0.99.99"), true);
  assert.equal(updates.isNewerVersion("0.31.2", "0.31.2"), false);
  assert.equal(updates.isNewerVersion("0.31.1", "0.31.2"), false);
  for (const bad of ["0.32", "0.32.0-beta.1", "v0.32.0", "", null, undefined, "latest", "1.2.3.4"]) {
    assert.equal(updates.isNewerVersion(bad, "0.31.2"), false, String(bad));
    assert.equal(updates.isNewerVersion("0.32.0", bad), false, String(bad));
  }
});

test("each platform reads the manifest electron-updater publishes for it", () => {
  assert.equal(updates.manifestNameFor("win32", "x64"), "latest.yml");
  assert.equal(updates.manifestNameFor("darwin", "arm64"), "latest-mac.yml");
  assert.equal(updates.manifestNameFor("linux", "x64"), "latest-linux.yml");
  assert.equal(updates.manifestNameFor("linux", "arm64"), "latest-linux-arm64.yml");
  assert.equal(updates.manifestNameFor("freebsd", "x64"), null);
});

test("manifest URLs point into the tagged release and refuse anything odd", () => {
  assert.deepEqual(updates.manifestUrls("0.32.0", "latest-linux.yml"), {
    manifest: "https://github.com/Leyline-Coding/scryme/releases/download/v0.32.0/latest-linux.yml",
    signature: "https://github.com/Leyline-Coding/scryme/releases/download/v0.32.0/latest-linux.yml.sig",
  });
  for (const version of ["../../evil", "0.32.0/../x", "0.32", "", null, "0.32.0?x=1"]) {
    assert.throws(() => updates.manifestUrls(version, "latest.yml"), /not a release version/, String(version));
  }
  for (const name of ["../latest.yml", "latest.yml/x", "evil.yml", "latest.yml.sig", null]) {
    assert.throws(() => updates.manifestUrls("0.32.0", name), /not an update manifest name/, String(name));
  }
});

test("only installs the app can replace by itself update in-app", () => {
  const keys = ["k"];
  const yes = () => true;
  const no = () => false;
  assert.equal(updates.installMode({ platform: "win32", keys }), "in-app");
  assert.equal(updates.installMode({
    platform: "linux", env: { APPIMAGE: "/home/u/Apps/scryme.AppImage" }, keys, canWrite: yes,
  }), "in-app");
  // An AppImage in a folder the user cannot write to: the updater would delete it and fail.
  assert.equal(updates.installMode({
    platform: "linux", env: { APPIMAGE: "/opt/scryme.AppImage" }, keys, canWrite: no,
  }), "notify");
  assert.equal(updates.installMode({
    platform: "linux", env: { APPIMAGE: "scryme.AppImage" }, keys, canWrite: yes,
  }), "notify", "a relative APPIMAGE is not trusted");
  assert.equal(updates.installMode({ platform: "linux", env: {}, keys, canWrite: yes }), "notify", ".deb");
  assert.equal(updates.installMode({ platform: "darwin", keys }), "notify");
  // No pinned key → nothing can be verified → never in-app.
  assert.equal(updates.installMode({ platform: "win32", keys: [] }), "notify");
});

test("the writability check reads the real folder", (t) => {
  const dir = tmpDir(t);
  const appImage = path.join(dir, "scryme.AppImage");
  assert.equal(updates.installMode({ platform: "linux", env: { APPIMAGE: appImage }, keys: ["k"] }), "in-app");
  assert.equal(updates.installMode({
    platform: "linux", env: { APPIMAGE: path.join(dir, "missing", "scryme.AppImage") }, keys: ["k"],
  }), "notify");
});

test("a manifest signed with a pinned key verifies and yields its version and digests", () => {
  const manifest = verify(signed());
  assert.equal(manifest.version, "0.32.0");
  assert.deepEqual([...manifest.digests].sort(), [DIGEST_A, DIGEST_B].sort());
});

test("a second pinned key is accepted, so keys can be rotated", () => {
  const s = signed();
  s.keys = [keyPair().publicKey, s.pair.publicKey];
  assert.equal(verify(s).version, "0.32.0");
  s.keys = ["not base64 at all!", "dG9vIHNob3J0", s.pair.publicKey];
  assert.equal(verify(s).version, "0.32.0", "a malformed pinned key is skipped, not fatal");
});

test("a tampered manifest, a foreign key or a missing signature is refused", () => {
  const s = signed();
  const unverified = /signature could not be verified/;
  // The attack this exists for: the release's installer and hash are both replaced.
  const swapped = Buffer.from(s.manifestBytes.toString().replaceAll(DIGEST_A, DIGEST_B));
  assert.throws(() => verify(s, { manifestBytes: swapped }), unverified);
  // Re-signed by someone else's key.
  const other = signed();
  assert.throws(() => verify({ ...other, keys: s.keys }), unverified);
  for (const signatureText of ["", "AAAA", "not base64", null, undefined, s.signatureText.slice(4)]) {
    assert.throws(() => verify(s, { signatureText }), unverified, String(signatureText));
  }
  assert.throws(() => verify(s, { keys: [] }), unverified);
});

test("a signature is bound to the manifest's file name", () => {
  const s = signed("latest-linux.yml");
  assert.throws(() => verify(s, { name: "latest-linux-arm64.yml" }), /signature could not be verified/);
  assert.equal(
    updates.verifyManifestSignature("latest.yml", s.manifestBytes, s.signatureText, s.keys), false);
});

test("a validly signed older release cannot be replayed as an update", () => {
  // Signed 0.31.0, served in answer to "0.32.0 is available".
  const old = signed("latest-linux.yml", "0.31.0");
  assert.throws(() => verify(old), /is for 0\.31\.0, not the offered 0\.32\.0/);
  // Offered and signed agree, but it is not newer than what is running.
  assert.throws(() => verify(old, { offeredVersion: "0.31.0" }), /not newer than this version/);
  const same = signed("latest-linux.yml", "0.31.2");
  assert.throws(() => verify(same, { offeredVersion: "0.31.2" }), /not newer than this version/);
});

test("a signed document that is not a usable manifest is refused", () => {
  const pair = keyPair();
  const sign = (text) => {
    const manifestBytes = Buffer.from(text);
    return {
      name: "latest.yml", manifestBytes, keys: [pair.publicKey],
      signatureText: updates.signManifest("latest.yml", manifestBytes, pair.privateKey),
    };
  };
  const unreadable = /could not be read/;
  assert.throws(() => verify(sign("- just\n- a list\n")), unreadable);
  assert.throws(() => verify(sign("version: 0.32.0\n")), unreadable, "no files");
  assert.throws(() => verify(sign("version: 0.32.0\nfiles:\n  - url: x\n    sha512: c2hvcnQ=\n")), unreadable,
    "a digest that is not 64 bytes");
  assert.throws(() => verify(sign("files:\n  - url: x\n    sha512: " + DIGEST_A + "\n")), unreadable, "no version");
  assert.throws(() => verify(sign("version: [unclosed\n")), unreadable, "invalid YAML");
  assert.throws(() => verify(sign("")), /missing or too large/);
  assert.throws(() => verify(sign("x".repeat(updates.MAX_MANIFEST_BYTES + 1))), /missing or too large/);
});

test("a downloaded installer must be one the signed manifest lists", async (t) => {
  const dir = tmpDir(t);
  const manifest = verify(signed());
  const good = path.join(dir, "scryme-0.32.0.AppImage");
  const bad = path.join(dir, "tampered.AppImage");
  fs.writeFileSync(good, "installer A");
  fs.writeFileSync(bad, "installer A plus a little extra");
  assert.equal(await updates.sha512File(good), DIGEST_A);
  assert.equal(await updates.downloadMatchesManifest(good, manifest), true);
  assert.equal(await updates.downloadMatchesManifest(bad, manifest), false);
  await assert.rejects(updates.downloadMatchesManifest(path.join(dir, "missing"), manifest));
});

test("pre-update backups are named for the running version and pruned oldest-first", () => {
  const name = updates.backupNameFor("0.31.2", new Date("2026-12-30T01:02:03.456Z"));
  assert.equal(name, "scryme-before-update-20261230T010203Z-v0.31.2.json");
  const names = [
    "scryme-before-update-20261201T000000Z-v0.30.0.json",
    "scryme-before-update-20261230T010203Z-v0.31.2.json",
    "scryme-before-update-20261215T000000Z-v0.31.0.json",
    "scryme-before-update-20261101T000000Z-v0.29.1.json",
    "notes.txt",
    "scryme-backup-20261201-000000.json",
  ];
  assert.deepEqual(updates.backupsToPrune(names, 3), ["scryme-before-update-20261101T000000Z-v0.29.1.json"]);
  assert.deepEqual(updates.backupsToPrune(names, 10), []);
  assert.equal(updates.backupsToPrune(names, 0).length, 4, "only its own files are ever pruned");
});

test("the signing script writes signatures the app accepts", (t) => {
  const dir = tmpDir(t);
  const keyFile = path.join(dir, "key.pem");
  const publicKey = signing.keygen(keyFile);
  assert.equal(Buffer.from(publicKey, "base64").length, 32);
  if (process.platform !== "win32") assert.equal(fs.statSync(keyFile).mode & 0o777, 0o600);
  assert.throws(() => signing.keygen(keyFile), /EEXIST/, "an existing key is never overwritten");

  const pem = fs.readFileSync(keyFile, "utf8");
  const files = ["latest.yml", "latest-linux.yml"].map((name) => {
    const file = path.join(dir, name);
    fs.writeFileSync(file, manifestText());
    return file;
  });
  assert.deepEqual(signing.sign(files, pem, [publicKey]), files.map((f) => `${f}.sig`));
  for (const file of files) {
    const manifest = updates.verifyManifest({
      name: path.basename(file),
      manifestBytes: fs.readFileSync(file),
      signatureText: fs.readFileSync(`${file}.sig`, "utf8"),
      keys: [publicKey],
      offeredVersion: "0.32.0",
      currentVersion: "0.31.2",
      parseYaml: yaml.load,
    });
    assert.equal(manifest.version, "0.32.0");
  }
});

test("the signing script refuses a key the app does not pin", (t) => {
  const dir = tmpDir(t);
  const keyFile = path.join(dir, "key.pem");
  signing.keygen(keyFile);
  const pem = fs.readFileSync(keyFile, "utf8");
  const file = path.join(dir, "latest.yml");
  fs.writeFileSync(file, manifestText());
  // Against the real pinned keys: a freshly generated key is not among them.
  assert.throws(() => signing.sign([file], pem), /not one of UPDATE_PUBLIC_KEYS/);
  assert.equal(fs.existsSync(`${file}.sig`), false);
  assert.throws(() => signing.sign([file], ""), /SCRYME_UPDATE_SIGNING_KEY is not set/);
  assert.throws(() => signing.sign([], pem), /usage/);
  const rsa = crypto.generateKeyPairSync("rsa", { modulusLength: 2048 }).privateKey
    .export({ format: "pem", type: "pkcs8" });
  assert.throws(() => signing.sign([file], rsa), /not an Ed25519 key/);
});
