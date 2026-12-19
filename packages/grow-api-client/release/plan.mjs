import { readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

export const stablePattern = /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/;
export const planPath = ".github/api-client-release-plan.json";
const root = fileURLToPath(new URL("../../../", import.meta.url));
const keys = ["apiVersion", "contractVersion", "reason"];

// The plan is the only source of the client version: it names the API release the
// client tracks, and the contract version it was built against.
export function parseReleasePlan(text) {
  let plan;
  try {
    plan = JSON.parse(text);
  } catch (error) {
    throw new Error(`Invalid release plan: ${error.message}`);
  }
  if (!plan || typeof plan !== "object" || Array.isArray(plan)) throw new Error("Invalid release plan: expected an object");
  const unknown = Object.keys(plan).filter((key) => !keys.includes(key));
  if (unknown.length) throw new Error(`Invalid release plan: unknown keys ${unknown.join(", ")}`);
  if (typeof plan.apiVersion !== "string" || !stablePattern.test(plan.apiVersion)) {
    throw new Error(`Invalid release plan: apiVersion must be MAJOR.MINOR.PATCH, got ${JSON.stringify(plan.apiVersion)}`);
  }
  if (!Number.isSafeInteger(plan.contractVersion) || plan.contractVersion < 1) {
    throw new Error(`Invalid release plan: contractVersion must be a positive integer, got ${JSON.stringify(plan.contractVersion)}`);
  }
  if (typeof plan.reason !== "string" || plan.reason.trim() === "") {
    throw new Error("Invalid release plan: reason must be a non-empty string");
  }
  return { apiVersion: plan.apiVersion, contractVersion: plan.contractVersion, reason: plan.reason };
}

export function readReleasePlan(directory = root) {
  let text;
  try {
    text = readFileSync(join(directory, planPath), "utf8");
  } catch (error) {
    if (error.code === "ENOENT") throw new Error(`Missing ${planPath}: publication refused`);
    throw error;
  }
  return parseReleasePlan(text);
}
