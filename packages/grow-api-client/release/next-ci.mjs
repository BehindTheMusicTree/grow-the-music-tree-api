import { appendFileSync, readFileSync } from "node:fs";
import { setTimeout as delay } from "node:timers/promises";

const ciWorkflows = ["validate.yml", "perf.yml"];
const publisher = "api-client-next.yml";
const observerPath = ".github/workflows/api-client-next-ci.yml";
const deferredStep = "Defer until develop CI succeeds";

function isDevelopPush(run, repository, sha) {
  return run?.event === "push" && run.head_branch === "develop" &&
    run.head_repository?.full_name?.toLowerCase() === repository.toLowerCase() &&
    /^[a-f0-9]{40}$/.test(run.head_sha) && run.head_sha === sha;
}

export async function readCI(actions, repository, sha) {
  if (!/^[a-f0-9]{40}$/.test(sha)) throw new Error(`Invalid candidate SHA: ${sha}`);
  const results = await Promise.all(ciWorkflows.map(async (workflow) => {
    const runs = await actions.pushRuns(workflow, sha);
    const run = runs.find((run) => isDevelopPush(run, repository, sha));
    return [workflow, run];
  }));
  return {
    runs: results.map(([, run]) => run),
    green: results.every(([, run]) => run?.status === "completed" && run.conclusion === "success"),
    settled: results.every(([, run]) => run?.status === "completed"),
    detail: results.map(([workflow, run]) =>
      `${workflow}=${run?.status === "completed" ? run.conclusion : run?.status ?? "missing"}`).join(", "),
  };
}

function includesNotifiedAttempt(ci, upstream) {
  return ci.runs.some((run) => run?.id === upstream.id && run.run_attempt >= upstream.run_attempt);
}

async function readCIOnCompletion(actions, repository, upstream, pause) {
  // A completion event can arrive before the run list reflects it.
  for (let attempt = 1; ; attempt++) {
    const last = attempt === 4;
    let ci;
    try {
      ci = await readCI(actions, repository, upstream.head_sha);
    } catch (error) {
      if (last) throw error;
    }
    if (ci && includesNotifiedAttempt(ci, upstream) && (ci.settled || last)) return ci;
    if (last) throw new Error(`CI run ${upstream.id} attempt ${upstream.run_attempt} was not visible: ${ci.detail}`);
    await pause();
  }
}

export async function observeCI(event, {
  // Allow one running publisher and its replacement to finish within their job budgets.
  actions, repository, report, pause = () => delay(10_000), attempts = 255,
}) {
  const upstream = event.workflow_run;
  const sha = upstream?.head_sha;
  if (!isDevelopPush(upstream, repository, sha) || upstream.conclusion !== "success") return;

  const ci = await readCIOnCompletion(actions, repository, upstream, pause);
  report(`Develop ${sha}: ${ci.detail}`);
  if (!ci.green) return;
  // A completion from before this workflow landed can arrive on the new default branch.
  if (!await actions.hasObserver(sha)) {
    report("Publisher recovery was not configured at this SHA");
    return;
  }

  let runId;
  let awaitingAttempt = 0;
  let rerunErrors = 0;
  let lastError;
  for (let poll = 0; poll < attempts; poll++) {
    if (poll > 0) await pause();
    const runs = await actions.pushRuns(publisher, sha);
    const run = runs.find((run) => isDevelopPush(run, repository, sha));
    if (!run) continue;
    if (run.id !== runId) {
      runId = run.id;
      report(`Publisher run: ${run.html_url}`);
    }
    if (run.status !== "completed" || run.run_attempt < awaitingAttempt) continue;

    const jobs = await actions.jobs(run.id, run.run_attempt);
    const gate = jobs.find(({ name }) => name === "Check develop CI");
    const build = jobs.find(({ name }) => name === "build");
    const publish = jobs.find(({ name }) => name === "publish");
    if (run.conclusion === "success" && publish?.conclusion === "success") {
      report(`Publication verified in attempt ${run.run_attempt}`);
      return;
    }
    const deferred = gate?.conclusion === "success" &&
      gate.steps?.some(({ name, conclusion }) => name === deferredStep && conclusion === "success");
    if (run.conclusion === "success" && build?.conclusion === "success" && publish?.conclusion === "skipped") {
      report(`Package inputs already covered in attempt ${run.run_attempt}`);
      return;
    }
    const cancelledBeforeBuild = run.conclusion === "cancelled" &&
      !build?.steps?.some(({ conclusion }) => conclusion === "success") &&
      (!build?.conclusion || ["skipped", "cancelled"].includes(build.conclusion));
    if (!cancelledBeforeBuild && !(run.conclusion === "success" && deferred)) {
      if (run.conclusion === "success") continue; // Job records may arrive after the run record.
      throw new Error(`Publisher ${run.id} attempt ${run.run_attempt} concluded ${run.conclusion}; rerun it to recover`);
    }

    // A CI rerun can change the verdict while we are waiting for a publisher attempt.
    const latestCI = await readCIOnCompletion(actions, repository, upstream, pause);
    if (!latestCI.green) {
      report(`CI changed while waiting: ${latestCI.detail}`);
      return;
    }
    if (rerunErrors >= 3) throw lastError;
    try {
      await actions.rerun(run.id);
      awaitingAttempt = run.run_attempt + 1;
      report(`Requested publisher attempt ${awaitingAttempt}`);
    } catch (error) {
      // Another operator can win the race between reading a completed attempt and requesting a rerun.
      lastError = error;
      rerunErrors++;
    }
  }
  throw new Error(`Timed out waiting for publisher ${runId ?? "push run"} at ${sha}`, { cause: lastError });
}

function githubActions({ GITHUB_API_URL, GITHUB_REPOSITORY, GH_TOKEN }) {
  if (!GH_TOKEN) throw new Error("Missing GitHub Actions token");
  async function request(path, { method = "GET", accept = "application/vnd.github+json" } = {}) {
    return fetch(`${GITHUB_API_URL}/repos/${GITHUB_REPOSITORY}/${path}`, {
      method,
      headers: { Accept: accept, Authorization: `Bearer ${GH_TOKEN}` },
      signal: AbortSignal.timeout(15_000),
    });
  }
  async function checked(path, options) {
    const response = await request(path, options);
    if (!response.ok) {
      throw new Error(`GitHub ${options?.method ?? "GET"} ${path}: HTTP ${response.status}: ${await response.text()}`);
    }
    return response;
  }
  return {
    async pushRuns(workflow, sha) {
      const query = new URLSearchParams({ branch: "develop", event: "push", head_sha: sha });
      const response = await checked(`actions/workflows/${workflow}/runs?${query}`);
      return (await response.json()).workflow_runs;
    },
    async jobs(id, attempt) {
      const response = await checked(`actions/runs/${id}/attempts/${attempt}/jobs`);
      return (await response.json()).jobs;
    },
    async hasObserver(sha) {
      const response = await request(`contents/${observerPath}?ref=${sha}`);
      if (response.status === 404) return false;
      if (!response.ok) throw new Error(`Could not check recovery workflow at ${sha}: HTTP ${response.status}`);
      return true;
    },
    async rerun(id) {
      await checked(`actions/runs/${id}/rerun`, { method: "POST" });
    },
  };
}

if (import.meta.main) {
  const { GITHUB_REPOSITORY: repository, GITHUB_SHA, GITHUB_EVENT_PATH } = process.env;
  const actions = githubActions(process.env);
  const report = (message) => {
    process.stdout.write(`${message}\n`);
    appendFileSync(process.env.GITHUB_STEP_SUMMARY, `- ${message}\n`);
  };
  if (process.argv[2] === "check") {
    const { green, detail } = await readCI(actions, repository, GITHUB_SHA);
    report(`Develop ${GITHUB_SHA}: ${detail}`);
    if (!green && process.argv[3] === "--require-green") {
      throw new Error(`Test and Perf must succeed at ${GITHUB_SHA} before publication`);
    }
    appendFileSync(process.env.GITHUB_OUTPUT, `green=${green}\n`);
  } else if (process.argv[2] === "observe") {
    await observeCI(JSON.parse(readFileSync(GITHUB_EVENT_PATH, "utf8")), { actions, repository, report });
  } else {
    throw new Error("Usage: next-ci.mjs check | observe");
  }
}
