// Copies the manifest, popup page and icons next to the compiled scripts. Load Unpacked from extension/dist.
import { cpSync, mkdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const dist = join(root, "dist");
mkdirSync(dist, { recursive: true });
cpSync(join(root, "manifest.json"), join(dist, "manifest.json"));
cpSync(join(root, "static"), dist, { recursive: true });
const m = JSON.parse(readFileSync(join(dist, "manifest.json"), "utf8"));
console.log(`Built InternPilot extension ${m.version} in ${dist}`);
