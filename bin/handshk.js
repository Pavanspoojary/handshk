#!/usr/bin/env node
"use strict";

const { spawnSync } = require("node:child_process");
const path = require("node:path");

const entry = path.resolve(__dirname, "..", "handshk.py");
const args = [entry, ...process.argv.slice(2)];

for (const py of ["python3", "python"]) {
  const res = spawnSync(py, args, { stdio: "inherit" });
  if (res.error && res.error.code === "ENOENT") {
    continue;
  }
  if (res.error) {
    console.error(`handshk: failed to launch ${py}: ${res.error.message}`);
    process.exit(1);
  }
  process.exit(res.status === null ? 1 : res.status);
}

console.error("handshk: Python 3 is required. Install Python 3.10+ and retry.");
process.exit(1);
