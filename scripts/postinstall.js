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
  { marker: path.join(home, ".claude"), dest: path.join(home, ".claude", "skills") },
  { marker: path.join(home, ".codex"), dest: path.join(home, ".codex", "skills") },
  { marker: path.join(home, ".gemini"), dest: path.join(home, ".gemini", "skills") },
  { marker: path.join(home, ".gemini", "config"), dest: path.join(home, ".gemini", "config", "skills") },
  { marker: path.join(home, ".gemini", "antigravity"), dest: path.join(home, ".gemini", "antigravity", "skills") },
  { marker: path.join(home, ".cursor"), dest: path.join(home, ".cursor", "skills") },
  { marker: path.join(home, ".config", "opencode"), dest: path.join(home, ".config", "opencode", "skills") },
  { marker: path.join(home, ".copilot"), dest: path.join(home, ".copilot", "skills") },
  { marker: path.join(home, ".codeium", "windsurf"), dest: path.join(home, ".codeium", "windsurf", "skills") },
  { marker: path.join(home, ".windsurf"), dest: path.join(home, ".windsurf", "skills") },
  { marker: path.join(home, ".cline"), dest: path.join(home, ".cline", "skills") },
  { marker: path.join(home, ".roo"), dest: path.join(home, ".roo", "skills") },
  { marker: path.join(home, ".kiro"), dest: path.join(home, ".kiro", "skills") },
  { marker: path.join(home, ".trae"), dest: path.join(home, ".trae", "skills") },
  { marker: path.join(home, ".qwen"), dest: path.join(home, ".qwen", "skills") },
  { marker: path.join(home, ".continue"), dest: path.join(home, ".continue", "skills") },
  { marker: path.join(home, ".codebuddy"), dest: path.join(home, ".codebuddy", "skills") },
  { marker: path.join(home, ".commandcode"), dest: path.join(home, ".commandcode", "skills") },
  { marker: path.join(home, ".zencoder"), dest: path.join(home, ".zencoder", "skills") },
  { marker: path.join(home, ".aider-desk"), dest: path.join(home, ".aider-desk", "skills") },
  { marker: path.join(home, ".config", "goose"), dest: path.join(home, ".config", "goose", "skills") },
  { marker: path.join(home, ".augment"), dest: path.join(home, ".augment", "skills") },
  { marker: path.join(home, ".junie"), dest: path.join(home, ".junie", "skills") },
  { marker: path.join(home, ".factory"), dest: path.join(home, ".factory", "skills") },
  { marker: path.join(home, ".config", "amp"), dest: path.join(home, ".config", "amp", "skills") },
  { marker: path.join(home, ".kilocode"), dest: path.join(home, ".kilocode", "skills") },
];

const linkType = process.platform === "win32" ? "junction" : "dir";
const skillSrcResolved = path.resolve(skillSrc);

function isManagedLink(linkPath) {
  const raw = fs.readlinkSync(linkPath);
  if (raw === skillSrc || path.resolve(raw) === skillSrcResolved) {
    return true;
  }
  const resolved = path.isAbsolute(raw) ? raw : path.resolve(path.dirname(linkPath), raw);
  try {
    return fs.realpathSync(resolved) === fs.realpathSync(skillSrcResolved);
  } catch {
    return path.resolve(resolved) === skillSrcResolved;
  }
}

for (const { marker, dest } of targets) {
  if (!fs.existsSync(marker)) continue;
  try {
    fs.mkdirSync(dest, { recursive: true });
    const link = path.join(dest, "handshk");
    try {
      const stat = fs.lstatSync(link);
      if (stat.isSymbolicLink()) {
        if (!isManagedLink(link)) {
          console.warn(`handshk: conflict skipped (unrelated symlink) -> ${link}`);
          continue;
        }
        fs.unlinkSync(link);
      } else {
        const kind = stat.isDirectory() ? "directory" : "file";
        console.warn(`handshk: conflict skipped (existing ${kind}) -> ${link}`);
        continue;
      }
    } catch (err) {
      if (err.code !== "ENOENT") continue;
    }
    fs.symlinkSync(skillSrc, link, linkType);
    console.log(`handshk: linked skill -> ${link}`);
  } catch (err) {
    console.warn(`handshk: skipped skill link at ${dest}: ${err.message}`);
  }
}
