import { realpathSync, writeFileSync } from "node:fs";
import { text } from "node:stream/consumers";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";

const environments = ["staging", "prod"];
const roles = ["global", "world"];
// Mirrors TMT_ID_PATTERN in grow/genre_graph/tmt_ids.py.
const tmtIdPattern = /^tmtg_[0-9a-hjkmnp-tv-z]{10}$/;

function requireText(value, label) {
  if (typeof value !== "string" || value === "") throw new Error(`Missing ${label}: ${JSON.stringify(value)}`);
  return value;
}

function requireList(value, label) {
  if (!Array.isArray(value)) throw new Error(`${label} is not a list: ${JSON.stringify(value)}`);
  return value;
}

export function renderRootContract(response, environment) {
  if (!environments.includes(environment)) throw new Error(`Unknown environment: ${JSON.stringify(environment)}`);
  const missing = requireList(response.missingRoots, "missingRoots");
  if (missing.length) throw new Error(`The graph lacks official roots, missingRoots: ${JSON.stringify(missing)}`);
  const warnings = requireList(response.unexpectedRoots, "unexpectedRoots").map(
    ({ name, nodeId }) => `unexpected root left out: ${name} (${nodeId})`,
  );
  const seen = new Set();
  const roots = requireList(response.roots, "roots").map(({ tmtId, name, role }) => {
    if (typeof tmtId !== "string" || !tmtIdPattern.test(tmtId)) throw new Error(`Bad tmtId: ${JSON.stringify(tmtId)}`);
    if (seen.has(tmtId)) throw new Error(`Duplicate tmtId: ${tmtId}`);
    seen.add(tmtId);
    if (!roles.includes(role)) throw new Error(`Unknown role: ${JSON.stringify(role)}`);
    return { tmtId, name: requireText(name, `name of ${tmtId}`), role };
  });
  const count = (role) => roots.filter((root) => root.role === role).length;
  if (count("global") === 0) throw new Error("No global root");
  if (count("world") !== 1) throw new Error(`Expected one world root, got ${count("world")}`);
  roots.sort((a, b) => roles.indexOf(a.role) - roles.indexOf(b.role) || (a.tmtId < b.tmtId ? -1 : 1));
  const contract = {
    schemaVersion: 1,
    source: {
      environment,
      revision: requireText(response.revision, "revision"),
      curationExportedOn: requireText(response.curationExportedOn, "curationExportedOn"),
    },
    roots,
  };
  return { content: `${JSON.stringify(contract, null, 2)}\n`, warnings };
}

// realpath: the temporary directory of macOS is a symlink, which import.meta.url resolves.
if (process.argv[1] && realpathSync(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const { values } = parseArgs({ options: { environment: { type: "string" } } });
  const { content, warnings } = renderRootContract(JSON.parse(await text(process.stdin)), values.environment);
  for (const warning of warnings) console.error(`Warning: ${warning}`);
  writeFileSync(new URL("../root-contract.json", import.meta.url), content);
}
