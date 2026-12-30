// Verification of in-app updates (#520). No Electron imports, so `npm test` exercises it under
// plain Node.
//
// The installers are not code-signed, and the SHA-512 electron-updater checks comes from
// latest*.yml — a file stored in the same GitHub release as the installer, so it proves nothing if
// the release is tampered with. This module adds a check that does not depend on the release: the
// release workflow signs each manifest with an Ed25519 key (scripts/sign-update-manifests.js) and
// the app pins the matching public key below. An update is installed only when
//   1. the manifest's signature verifies against a pinned key,
//   2. the signed manifest names the version that was offered, and that version is newer than the
//      running one (a replayed older manifest cannot downgrade the app), and
//   3. the downloaded file's SHA-512 is one the signed manifest lists.
// What this does not cover: someone able to run the signing job itself. See desktop/README.md.

const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");

const RELEASE_DOWNLOAD_URL = "https://github.com/Leyline-Coding/scryme/releases/download";

// Raw 32-byte Ed25519 public keys, base64. More than one may be listed so a key can be rotated:
// ship a release that pins both, then sign with the new one. With none listed the app never
// installs an update itself and only points at the download page.
const UPDATE_PUBLIC_KEYS = Object.freeze([
  "JwIwtoYpLiDo8AX3HKJCEl4s67yuThbVLevzS57uxT8=",
]);

// Bound into every signature, with the manifest's file name, so a signature is only ever valid for
// "this is scryme's update manifest called <name>" — not for another file, or another purpose.
const SIGNATURE_CONTEXT = "scryme-update-manifest-v1";

// A manifest is a few hundred bytes; anything much larger is not one.
const MAX_MANIFEST_BYTES = 64 * 1024;

const SPKI_ED25519_PREFIX = Buffer.from("302a300506032b6570032100", "hex");
const SEMVER = /^(\d+)\.(\d+)\.(\d+)$/;

function parseVersion(version) {
  const m = SEMVER.exec(String(version ?? ""));
  return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null;
}

// Plain x.y.z only — scryme does not publish pre-releases to the update feed, so anything else is
// treated as "not a version" rather than guessed at.
function isNewerVersion(candidate, current) {
  const a = parseVersion(candidate);
  const b = parseVersion(current);
  if (!a || !b) return false;
  for (let i = 0; i < 3; i++) {
    if (a[i] !== b[i]) return a[i] > b[i];
  }
  return false;
}

// The manifest electron-updater reads for this platform and architecture (its channel file).
function manifestNameFor(platform, arch) {
  if (platform === "win32") return "latest.yml";
  if (platform === "darwin") return "latest-mac.yml";
  if (platform === "linux") return arch === "x64" ? "latest-linux.yml" : `latest-linux-${arch}.yml`;
  return null;
}

function manifestUrls(version, name) {
  if (!parseVersion(version)) throw new Error(`not a release version: ${String(version).slice(0, 40)}`);
  if (!/^latest[a-z0-9-]*\.yml$/.test(String(name))) throw new Error("not an update manifest name");
  const manifest = `${RELEASE_DOWNLOAD_URL}/v${version}/${name}`;
  return { manifest, signature: `${manifest}.sig` };
}

function defaultCanWrite(dir) {
  try {
    fs.accessSync(dir, fs.constants.W_OK);
    return true;
  } catch {
    return false;
  }
}

// How this install can be updated:
//   "in-app" — download, verify and install from inside the app
//   "notify" — say a new version exists and open the download page
// In-app needs a pinned key and an install the app can replace by itself: the Windows NSIS install,
// or a Linux AppImage whose folder is writable (the updater deletes the old file and moves the new
// one in; if it could not, the user would be left with no app). The .deb needs root, and an
// unsigned macOS app cannot replace itself, so both only notify.
function installMode({ platform, env = {}, keys = UPDATE_PUBLIC_KEYS, canWrite = defaultCanWrite }) {
  if (!keys || keys.length === 0) return "notify";
  if (platform === "win32") return "in-app";
  if (platform === "linux") {
    const appImage = env.APPIMAGE;
    if (appImage && path.isAbsolute(appImage) && canWrite(path.dirname(appImage))) return "in-app";
  }
  return "notify";
}

function publicKeyFrom(base64Key) {
  const raw = Buffer.from(String(base64Key), "base64");
  if (raw.length !== 32) throw new Error("an update public key must be 32 bytes");
  return crypto.createPublicKey({
    key: Buffer.concat([SPKI_ED25519_PREFIX, raw]), format: "der", type: "spki",
  });
}

// The exact bytes that are signed for a manifest.
function signedMessage(name, manifestBytes) {
  return Buffer.concat([Buffer.from(`${SIGNATURE_CONTEXT}\n${name}\n`, "utf8"), Buffer.from(manifestBytes)]);
}

function signManifest(name, manifestBytes, privateKey) {
  return crypto.sign(null, signedMessage(name, manifestBytes), privateKey).toString("base64");
}

// True when `signatureText` (base64, as stored in <name>.sig) is a signature over this manifest by
// one of the pinned keys. Never throws: a malformed signature or key is simply "not verified".
function verifyManifestSignature(name, manifestBytes, signatureText, keys = UPDATE_PUBLIC_KEYS) {
  const signature = Buffer.from(String(signatureText ?? "").trim(), "base64");
  if (signature.length !== 64) return false;
  const message = signedMessage(name, manifestBytes);
  for (const key of keys || []) {
    try {
      if (crypto.verify(null, message, publicKeyFrom(key), signature)) return true;
    } catch {
      // a malformed pinned key verifies nothing
    }
  }
  return false;
}

function isSha512(base64Digest) {
  return Buffer.from(base64Digest, "base64").length === 64;
}

// Reduce a parsed latest*.yml to what installing needs: its version and the SHA-512 of every file
// it lists. Throws when the document is not a usable manifest.
function readManifest(doc) {
  if (!doc || typeof doc !== "object" || Array.isArray(doc)) throw new Error("the manifest is not a mapping");
  const version = String(doc.version ?? "");
  if (!parseVersion(version)) throw new Error("the manifest has no release version");
  const digests = new Set();
  for (const file of Array.isArray(doc.files) ? doc.files : []) {
    if (file && typeof file.sha512 === "string" && isSha512(file.sha512)) digests.add(file.sha512);
  }
  if (digests.size === 0) throw new Error("the manifest lists no files");
  return { version, digests };
}

// Verify the signature, then parse and sanity-check the manifest. `parseYaml` is js-yaml's `load`,
// passed in so this module stays dependency-free. Returns { version, digests } or throws an Error
// whose message can be shown to the user.
function verifyManifest({ name, manifestBytes, signatureText, offeredVersion, currentVersion,
                          parseYaml, keys = UPDATE_PUBLIC_KEYS }) {
  if (!manifestBytes || manifestBytes.length === 0 || manifestBytes.length > MAX_MANIFEST_BYTES) {
    throw new Error("The update manifest is missing or too large.");
  }
  if (!verifyManifestSignature(name, manifestBytes, signatureText, keys)) {
    throw new Error("The update's signature could not be verified.");
  }
  let manifest;
  try {
    manifest = readManifest(parseYaml(Buffer.from(manifestBytes).toString("utf8")));
  } catch (err) {
    throw new Error(`The signed update manifest could not be read (${err.message}).`);
  }
  if (manifest.version !== String(offeredVersion)) {
    throw new Error(`The signed manifest is for ${manifest.version}, not the offered ${offeredVersion}.`);
  }
  if (!isNewerVersion(manifest.version, currentVersion)) {
    throw new Error(`The signed manifest (${manifest.version}) is not newer than this version.`);
  }
  return manifest;
}

function sha512File(file) {
  return new Promise((resolve, reject) => {
    const hash = crypto.createHash("sha512");
    fs.createReadStream(file)
      .on("error", reject)
      .on("data", (chunk) => hash.update(chunk))
      .on("end", () => resolve(hash.digest("base64")));
  });
}

// Whether a downloaded installer is one the signed manifest lists.
async function downloadMatchesManifest(file, manifest) {
  return manifest.digests.has(await sha512File(file));
}

// Backups taken before an update are named for the version they were taken on; keep the newest few.
const BACKUP_NAME = /^scryme-before-update-\d{8}T\d{6}Z-v\d+\.\d+\.\d+\.json$/;

function backupNameFor(currentVersion, now = new Date()) {
  const stamp = now.toISOString().replace(/[-:]/g, "").replace(/\.\d+Z$/, "Z");
  return `scryme-before-update-${stamp}-v${currentVersion}.json`;
}

function backupsToPrune(names, keep) {
  const ours = names.filter((n) => BACKUP_NAME.test(n)).sort();
  return ours.slice(0, Math.max(0, ours.length - keep));
}

module.exports = {
  UPDATE_PUBLIC_KEYS,
  MAX_MANIFEST_BYTES,
  isNewerVersion,
  manifestNameFor,
  manifestUrls,
  installMode,
  publicKeyFrom,
  signManifest,
  verifyManifestSignature,
  readManifest,
  verifyManifest,
  sha512File,
  downloadMatchesManifest,
  backupNameFor,
  backupsToPrune,
};
