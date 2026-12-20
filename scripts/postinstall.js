"use strict";

const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

if (process.env.HANDSHK_SKIP_POSTINSTALL === "1") {
  process.exit(0);
}

const repoDir = path.resolve(__dirname, "..");
const skillSrc = path.join(repoDir, "skills", "handshk");
const home = os.homedir();

if (!fs.existsSync(skillSrc) || !home) {
  process.exit(0);
}

const targets = [
  { marker: home, dest: path.join(home, ".agents", "skills") },
  { marker: path.join(home, ".codex"), dest: path.join(home, ".codex", "skills") },
  { marker: path.join(home, ".gemini", "config"), dest: path.join(home, ".gemini", "config", "skills") },
  { marker: path.join(home, ".claude"), dest: path.join(home, ".claude", "skills") },
];

for (const { marker, dest } of targets) {
  if (!fs.existsSync(marker)) continue;
  try {
    fs.mkdirSync(dest, { recursive: true });
    const link = path.join(dest, "handshk");
    try {
      const stat = fs.lstatSync(link);
      if (stat.isSymbolicLink() || stat.isFile()) {
        fs.unlinkSync(link);
      } else {
        continue;
      }
    } catch (err) {
      if (err.code !== "ENOENT") continue;
    }
    fs.symlinkSync(skillSrc, link, "dir");
    console.log(`handshk: linked skill -> ${link}`);
  } catch (err) {
    console.warn(`handshk: skipped skill link at ${dest}: ${err.message}`);
  }
}
