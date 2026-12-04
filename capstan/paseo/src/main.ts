// capstan-paseo: Capstan's only Paseo client.
//
// Why TypeScript when the rest of Capstan is Python: Paseo's CLI can only reach
// another daemon by its endpoint and credentials, but its TypeScript SDK
// (@getpaseo/client) can reach any connected host by server ID through the local
// daemon, which already holds that connection. There is no Python client, and
// doing these calls through an agent's MCP tools would spend tokens on what are
// plain API calls. So this file stays small and limited to Paseo I/O: it prints
// JSON and the Python scripts make the decisions. See D-021 in
// docs/designs/capstan/decisions.md.
//
// Node runs this file directly with type stripping, so it uses only erasable
// TypeScript syntax and needs no build step.

import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { parseArgs } from "node:util";
import { createPaseoClient } from "@getpaseo/client";
import type {
  PaseoApi,
  PaseoClient,
  PaseoClientConfig,
  PaseoWorkspaceHandle,
} from "@getpaseo/client";

const USAGE = `usage: capstan-paseo <command> [options]

commands:
  snapshot                       hosts, their metadata, and Capstan agents on each
  providers [--server ID]        providers available on a host
  models --provider P [--server ID]
                                 models a provider offers on a host
  worktree --repo PATH --branch B --base REF --title T [--server ID]
                                 a Paseo worktree workspace on a new branch
  directory --path PATH --title T [--server ID]
                                 a Paseo workspace on an existing directory
  workspace-agents --workspace ID [--server ID]
                                 every live agent in a workspace, labeled or not
  archive-agent --agent ID [--server ID]
  archive-workspace --workspace ID [--server ID]
                                 archive a workspace; a worktree with changes is kept
  run --cwd PATH --script S [--server ID]
                                 run a bash script on a host through a Paseo terminal
  launch --provider P/M --title T (--workspace ID | --cwd PATH) [--server ID]
         [--label K=V ...] [--thinking ID] [--mode ID] [--options JSON] < prompt
  detach --agent ID [--server ID]
  set-meta --registration ID --meta K=V [--meta K=V ...]   replace a host's metadata

Output is JSON on stdout. Without --server, commands act on this daemon.`;

const AGENT_PAGE_LIMIT = 200;
const CAPSTAN_LABEL_PREFIX = "capstan.";
const WORKLOAD_LABEL = "workload";

class UsageError extends Error {}

type Options = {
  server?: string;
  registration?: string;
  agent?: string;
  provider?: string;
  title?: string;
  workspace?: string;
  cwd?: string;
  thinking?: string;
  mode?: string;
  label?: string[];
  meta?: string[];
  repo?: string;
  branch?: string;
  base?: string;
  path?: string;
  script?: string;
  options?: string;
};

// The CLI authenticates to its own daemon with the local credential file rather
// than the daemon password. createPaseoClient forwards this option to the
// underlying DaemonClient, but PaseoClientConfig doesn't declare it in 0.19.1.
type LocalClientConfig = PaseoClientConfig & { localCredential: () => string };

function paseoHome(): string {
  return process.env.PASEO_HOME ?? join(homedir(), ".paseo");
}

// The daemon's own config says where it listens; the CLI reads the same file.
function daemonUrl(): string {
  const configPath = join(paseoHome(), "config.json");
  const config = JSON.parse(readFileSync(configPath, "utf8"));
  const listen: unknown = config?.daemon?.listen;
  const isHostAndPort = typeof listen === "string" && /^[^/]+:\d+$/.test(listen);
  if (!isHostAndPort) {
    throw new Error(`unsupported daemon.listen in ${configPath}: ${String(listen)}`);
  }
  return `ws://${listen}/ws`;
}

function localCredential(): string {
  return readFileSync(join(paseoHome(), "local-credential"), "utf8").trim();
}

async function connect(): Promise<PaseoClient> {
  const config: LocalClientConfig = { url: daemonUrl(), localCredential };
  const client = createPaseoClient(config);
  await client.connect();
  return client;
}

// Runs `action` against this daemon or a connected host, releasing the host scope after.
async function onServer<T>(
  client: PaseoClient,
  serverId: string | undefined,
  action: (api: PaseoApi) => Promise<T>,
): Promise<T> {
  if (serverId === undefined) {
    return action(client);
  }
  const remote = await client.hosts.client(serverId);
  try {
    return await action(remote);
  } finally {
    await remote.dispose();
  }
}

function parseLabels(pairs: string[] | undefined): Record<string, string> {
  const labels: Record<string, string> = {};
  for (const pair of pairs ?? []) {
    const separator = pair.indexOf("=");
    if (separator <= 0) {
      throw new UsageError(`expected KEY=VALUE, got: ${pair}`);
    }
    labels[pair.slice(0, separator)] = pair.slice(separator + 1);
  }
  return labels;
}

function isCapstanAgent(labels: Record<string, string>): boolean {
  return Object.keys(labels).some(
    (key) => key === WORKLOAD_LABEL || key.startsWith(CAPSTAN_LABEL_PREFIX),
  );
}

type AgentSummary = {
  serverId: string;
  id: string;
  title: string | null;
  status: string;
  labels: Record<string, string>;
  workspaceId: string | null;
  provider: string;
  model: string | null;
};

// Every live agent on a host that `keep` accepts, across all pages.
async function listAgents(
  api: PaseoApi,
  serverId: string,
  keep: (agent: AgentSummary) => boolean,
) {
  const agents: AgentSummary[] = [];
  let cursor: string | undefined;
  do {
    const page = await api.agents.list({
      includeBackground: true,
      filter: { includeBackground: true },
      // Creation time doesn't change between pages, so a busy agent can't slip
      // past the cursor the way it could under the default last-updated order.
      sort: [{ key: "created_at", direction: "asc" }],
      page: { limit: AGENT_PAGE_LIMIT, cursor },
    });
    for (const { agent } of page.entries) {
      const summary = {
        serverId,
        id: agent.id,
        title: agent.title ?? null,
        status: agent.status,
        labels: agent.labels ?? {},
        workspaceId: agent.workspaceId ?? null,
        provider: agent.provider,
        model: agent.model ?? null,
      };
      if (keep(summary)) {
        agents.push(summary);
      }
    }
    cursor = page.pageInfo.hasMore ? (page.pageInfo.nextCursor ?? undefined) : undefined;
  } while (cursor !== undefined);
  return agents;
}

function listCapstanAgents(api: PaseoApi, serverId: string) {
  return listAgents(api, serverId, (agent) => isCapstanAgent(agent.labels));
}

// A host whose agents can't be listed is reported with `agentsKnown: false`, so
// callers can refuse to schedule on it rather than assume it is idle.
async function snapshot(client: PaseoClient) {
  const directory = await client.hosts.list();
  const self = directory.self;
  const agents = await listCapstanAgents(client, self.serverId);
  const hosts = [];
  for (const host of directory.hosts) {
    const summary = {
      registrationId: host.registrationId,
      serverId: host.serverId,
      label: host.label,
      status: host.status,
      enabled: host.enabled,
      metadata: host.metadata ?? {},
      agentsKnown: false,
      error: null as string | null,
    };
    const serverId = host.serverId;
    const isReachable = serverId !== null && host.enabled && host.status === "online";
    if (isReachable) {
      try {
        const hostAgents = await onServer(client, serverId, (api) =>
          listCapstanAgents(api, serverId),
        );
        agents.push(...hostAgents);
        summary.agentsKnown = true;
      } catch (error) {
        summary.error = error instanceof Error ? error.message : String(error);
      }
    }
    hosts.push(summary);
  }
  return { self: { serverId: self.serverId, label: self.label }, hosts, agents };
}

async function readStdin(): Promise<string> {
  const chunks: Buffer[] = [];
  for await (const chunk of process.stdin) {
    chunks.push(chunk as Buffer);
  }
  return Buffer.concat(chunks).toString("utf8").trim();
}

async function createWorkspace(client: PaseoClient, options: Options, command: string) {
  const { repo, branch, base, path, title, server } = options;
  let source;
  if (command === "worktree") {
    if (!repo || !branch || !base || !title) {
      throw new UsageError("worktree needs --repo, --branch, --base, and --title");
    }
    source = { kind: "worktree", cwd: repo, action: "branch-off", baseBranch: base, branchName: branch } as const;
  } else {
    if (!path || !title) {
      throw new UsageError("directory needs --path and --title");
    }
    source = { kind: "directory", path } as const;
  }
  const workspace = await onServer(client, server, (api) => api.workspaces.create({ title, source }));
  return {
    serverId: server ?? null,
    workspaceId: workspace.id,
    directory: workspace.directory,
    name: workspace.name,
  };
}

const RUN_DONE = "__capstan_exit=";
const RUN_POLL_MS = 500;
const RUN_TIMEOUT_MS = 10 * 60 * 1000;

// Paseo has no "run a command on that host" call, so this drives a terminal: the
// script prints a marker with its exit code, then waits on stdin so the terminal
// stays up until its output is captured. A terminal needs a workspace, so each run
// makes a hidden one on `cwd` and archives it after; archiving leaves files alone.
async function runScript(client: PaseoClient, options: Options) {
  const { cwd, script, server } = options;
  if (!cwd || !script) {
    throw new UsageError("run needs --cwd and --script");
  }
  // The subshell keeps the script's own `exit` from skipping the marker.
  const wrapped = `(\n${script}\n)\nprintf '\\n${RUN_DONE}%s\\n' "$?"\nread -r _`;
  return onServer(client, server, async (api) => {
    const workspace = await api.workspaces.create({
      title: "capstan run",
      background: true,
      source: { kind: "directory", path: cwd },
    });
    try {
      return await captureRun(workspace, cwd, wrapped, server);
    } finally {
      await api.workspaces.archive(workspace);
    }
  });
}

async function captureRun(
  workspace: PaseoWorkspaceHandle,
  cwd: string,
  wrapped: string,
  server: string | undefined,
) {
  const terminal = await workspace.terminals.create({
    cwd,
    name: "capstan run",
    command: "bash",
    args: ["-c", wrapped],
  });
  try {
    const deadline = Date.now() + RUN_TIMEOUT_MS;
    while (Date.now() < deadline) {
      const { lines } = await terminal.capture({ start: 0, stripAnsi: true });
      const done = lines.findLastIndex((line) => line.startsWith(RUN_DONE));
      if (done >= 0) {
        const exitCode = Number(lines[done].slice(RUN_DONE.length));
        const output = lines.slice(0, done).join("\n").trim();
        return { serverId: server ?? null, exitCode, output };
      }
      await new Promise((resolve) => setTimeout(resolve, RUN_POLL_MS));
    }
    throw new Error(`run timed out after ${RUN_TIMEOUT_MS / 1000}s`);
  } finally {
    await terminal.kill();
  }
}

async function launch(client: PaseoClient, options: Options) {
  const { provider, title, workspace, cwd, server } = options;
  if (!provider || !title) {
    throw new UsageError("launch needs --provider and --title");
  }
  // Exactly one of the two, so `cwd` is set whenever `workspace` isn't.
  const hasOnePlacement = Boolean(workspace) !== Boolean(cwd);
  if (!hasOnePlacement) {
    throw new UsageError("launch needs exactly one of --workspace or --cwd");
  }
  const prompt = await readStdin();
  if (!prompt) {
    throw new UsageError("launch reads the agent's prompt from stdin");
  }

  const config = {
    provider,
    ...(options.thinking ? { thinkingOptionId: options.thinking } : {}),
    ...(options.mode ? { modeId: options.mode } : {}),
    ...(options.options ? { options: JSON.parse(options.options) } : {}),
  };
  const request = { config, title, prompt, labels: parseLabels(options.label) };

  const agent = await onServer(client, server, (api) => {
    if (workspace) {
      return api.workspaces.ref(workspace).agents.create(request);
    }
    return api.agents.create({ ...request, cwd: cwd as string });
  });
  return { serverId: agent.address.serverId, agentId: agent.id, workspaceId: agent.workspaceId };
}

const STRING = { type: "string" } as const;
const REPEATED = { type: "string", multiple: true } as const;

// Each command accepts only its own flags, so a mistyped flag fails instead of
// being ignored; `set-meta` with `--label` would otherwise wipe a host's tags.
const COMMAND_OPTIONS = {
  snapshot: {},
  providers: { server: STRING },
  models: { server: STRING, provider: STRING },
  launch: {
    server: STRING,
    provider: STRING,
    title: STRING,
    workspace: STRING,
    cwd: STRING,
    thinking: STRING,
    mode: STRING,
    options: STRING,
    label: REPEATED,
  },
  worktree: { server: STRING, repo: STRING, branch: STRING, base: STRING, title: STRING },
  directory: { server: STRING, path: STRING, title: STRING },
  run: { server: STRING, cwd: STRING, script: STRING },
  "archive-workspace": { server: STRING, workspace: STRING },
  "archive-agent": { server: STRING, agent: STRING },
  "workspace-agents": { server: STRING, workspace: STRING },
  detach: { server: STRING, agent: STRING },
  "set-meta": { registration: STRING, meta: REPEATED },
} as const;

type Command = keyof typeof COMMAND_OPTIONS;

function parseCommand(argv: string[]): { command: Command; values: Options } {
  const [command, ...rest] = argv;
  const isKnown = command !== undefined && Object.hasOwn(COMMAND_OPTIONS, command);
  if (!isKnown) {
    const isHelp = command === undefined || command === "help" || command === "--help";
    throw new UsageError(isHelp ? "" : `unknown command: ${command}`);
  }
  const knownCommand = command as Command;
  try {
    const { values } = parseArgs({ args: rest, options: COMMAND_OPTIONS[knownCommand] });
    return { command: knownCommand, values: values as Options };
  } catch (error) {
    throw new UsageError(error instanceof Error ? error.message : String(error));
  }
}

async function main(argv: string[]): Promise<unknown> {
  const { command, values } = parseCommand(argv);

  const client = await connect();
  try {
    switch (command) {
      case "snapshot":
        return await snapshot(client);
      case "providers":
        return await onServer(client, values.server, (api) => api.providers.listAvailable());
      case "models": {
        if (!values.provider) {
          throw new UsageError("models needs --provider");
        }
        const provider = values.provider;
        return await onServer(client, values.server, (api) => api.providers.listModels(provider));
      }
      case "worktree":
      case "directory":
        return await createWorkspace(client, values, command);
      case "run":
        return await runScript(client, values);
      case "workspace-agents": {
        if (!values.workspace) {
          throw new UsageError("workspace-agents needs --workspace");
        }
        const workspaceId = values.workspace;
        return await onServer(client, values.server, async (api) => {
          const serverId = values.server ?? (await client.hosts.list()).self.serverId;
          const agents = await listAgents(api, serverId, (a) => a.workspaceId === workspaceId);
          return { workspaceId, agents };
        });
      }
      case "archive-agent": {
        if (!values.agent) {
          throw new UsageError("archive-agent needs --agent");
        }
        const agentId = values.agent;
        return await onServer(client, values.server, (api) => api.agents.ref(agentId).archive());
      }
      case "archive-workspace": {
        if (!values.workspace) {
          throw new UsageError("archive-workspace needs --workspace");
        }
        const workspaceId = values.workspace;
        return await onServer(client, values.server, (api) => api.workspaces.archive(workspaceId));
      }
      case "launch":
        return await launch(client, values);
      case "detach": {
        if (!values.agent) {
          throw new UsageError("detach needs --agent");
        }
        const agentId = values.agent;
        await onServer(client, values.server, (api) => api.agents.ref(agentId).detach());
        return { serverId: values.server ?? null, agentId, detached: true };
      }
      case "set-meta": {
        // A registration ID names exactly one saved host; a server ID can be shared
        // by a stale duplicate registration of the same machine.
        if (!values.registration) {
          throw new UsageError("set-meta needs --registration; this daemon has no metadata");
        }
        const directory = await client.hosts.list();
        const host = directory.hosts.find(
          (entry) => entry.registrationId === values.registration,
        );
        if (!host) {
          throw new Error(`no host registration ${values.registration}`);
        }
        const metadata = parseLabels(values.meta);
        if (Object.keys(metadata).length === 0) {
          throw new UsageError("set-meta needs at least one --meta; it replaces the whole map");
        }
        await client.hosts.update(host.registrationId, { metadata });
        return { registrationId: host.registrationId, label: host.label, metadata };
      }
    }
  } finally {
    await client.close();
  }
}

try {
  const result = await main(process.argv.slice(2));
  process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
} catch (error) {
  if (error instanceof UsageError) {
    if (error.message) {
      process.stderr.write(`capstan-paseo: ${error.message}\n`);
    }
    process.stderr.write(`${USAGE}\n`);
    process.exit(2);
  }
  const message = error instanceof Error ? error.message : String(error);
  process.stderr.write(`capstan-paseo: ${message}\n`);
  process.exit(1);
}
