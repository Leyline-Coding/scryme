#!/usr/bin/env node
// Signing side of verified in-app updates (#520); src/updates.js is the verifying side.
//
//   node scripts/update-signing.js keygen <private-key-file>
//       Create an Ed25519 key pair. The private key (PEM) is written to the file, readable by its
//       owner only, and never printed; the public key is printed for UPDATE_PUBLIC_KEYS in
//       src/updates.js.
//
//   SCRYME_UPDATE_SIGNING_KEY=<private key PEM> node scripts/update-signing.js sign <latest*.yml>...
//       Write <file>.sig next to each manifest. Used by .github/workflows/desktop-release.yml.
//       Fails if the key is not one the app pins, so a release is never published with signatures
//       every installed app would reject.

const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");

const updates = require("../src/updates");

function rawPublicKey(key) {
  // The last 32 bytes of an Ed25519 SubjectPublicKeyInfo are the key itself.
  return crypto.createPublicKey(key).export({ format: "der", type: "spki" }).subarray(-32).toString("base64");
}

function keygen(file) {
  if (!file) throw new Error("usage: update-signing.js keygen <private-key-file>");
  const { privateKey } = crypto.generateKeyPairSync("ed25519");
  // wx: never overwrite an existing key — losing it means installed apps can no longer be updated.
  fs.writeFileSync(file, privateKey.export({ format: "pem", type: "pkcs8" }), { mode: 0o600, flag: "wx" });
  return rawPublicKey(privateKey);
}

function sign(files, pem, keys = updates.UPDATE_PUBLIC_KEYS) {
  if (files.length === 0) throw new Error("usage: update-signing.js sign <manifest>...");
  if (!pem || !pem.trim()) throw new Error("SCRYME_UPDATE_SIGNING_KEY is not set");
  const privateKey = crypto.createPrivateKey(pem);
  if (privateKey.asymmetricKeyType !== "ed25519") throw new Error("the signing key is not an Ed25519 key");
  if (!keys.includes(rawPublicKey(privateKey))) {
    throw new Error("the signing key is not one of UPDATE_PUBLIC_KEYS in src/updates.js");
  }
  const written = [];
  for (const file of files) {
    const name = path.basename(file);
    const bytes = fs.readFileSync(file);
    const signature = updates.signManifest(name, bytes, privateKey);
    if (!updates.verifyManifestSignature(name, bytes, signature, keys)) {
      throw new Error(`the signature written for ${name} does not verify`);
    }
    fs.writeFileSync(`${file}.sig`, `${signature}\n`);
    written.push(`${file}.sig`);
  }
  return written;
}

function main(argv, env) {
  const [command, ...rest] = argv;
  if (command === "keygen") {
    process.stdout.write(`${keygen(rest[0])}\n`);
  } else if (command === "sign") {
    for (const file of sign(rest, env.SCRYME_UPDATE_SIGNING_KEY)) process.stdout.write(`signed ${file}\n`);
  } else {
    throw new Error("usage: update-signing.js keygen <private-key-file> | sign <manifest>...");
  }
}

if (require.main === module) {
  try {
    main(process.argv.slice(2), process.env);
  } catch (err) {
    process.stderr.write(`update-signing: ${err.message}\n`);
    process.exit(1);
  }
}

module.exports = { keygen, sign, rawPublicKey };
