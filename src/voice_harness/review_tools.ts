import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { join } from "node:path";

const require = createRequire(join(process.env.VOICE_REVIEW_PI_DIR!, "package.json"));
const { Type } = require("typebox");

export default function (pi) {
  const files = JSON.parse(readFileSync(process.env.VOICE_REVIEW_SNAPSHOT!, "utf8"));
  pi.registerTool({
    name: "read_snapshot",
    label: "Read review snapshot",
    description: "Read numbered lines from a file in the granted snapshot. Call again with next_line to continue.",
    parameters: Type.Object({
      path: Type.String({ description: "Exact path from the snapshot inventory" }),
      start_line: Type.Optional(Type.Integer({ minimum: 1 })),
    }),
    async execute(_id, { path, start_line = 1 }) {
      if (!Object.hasOwn(files, path)) throw new Error("Path is outside the granted snapshot");
      const lines = files[path].split(/\r?\n/);
      const result = [];
      let length = 0;
      let line = start_line;
      while (line <= lines.length && line < start_line + 120 && length < 12000) {
        const entry = `${line}: ${lines[line - 1].slice(0, 3000)}`;
        result.push(entry + (lines[line - 1].length > 3000 ? " [line truncated]" : ""));
        length += entry.length;
        line += 1;
      }
      const text = JSON.stringify({ path, lines: result, next_line: line <= lines.length ? line : null });
      return { content: [{ type: "text", text }], details: {} };
    },
  });
}
