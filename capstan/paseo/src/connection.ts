import { readFileSync } from "node:fs";
import { readFile } from "node:fs/promises";
import { homedir, uptime } from "node:os";
import { join, resolve } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { getDaemonAuthFailureReason } from "@getpaseo/client/internal/daemon-client";

const PID_READ_ATTEMPTS = 10;
const PID_READ_RETRY_MS = 50;
const READY_POLL_MS = 100;
const DEFAULT_READY_TIMEOUT_MS = 5000;
const BOOT_CLOCK_SKEW_MS = 5000;

export type LocalAuthKind = "owner-ipc" | "password" | "legacy-local-credential" | "none";

export type LocalConnection = {
  endpoint: string;
  auth: LocalAuthKind;
  password?: string;
  legacyLocalCredential?: string;
};

type PidRecord = {
  pid: number;
  startedAt: string;
  listen: string | null;
  serverId?: string | null;
  ownerEndpoint?: string;
  bootId?: string;
};

type WorkerOwnerRecord = {
  pid: number;
  supervisorPid: number;
  serverId: string;
  ownerEndpoint: string;
  startedAt: string;
  bootId?: string;
};

let cachedBootId: string | null | undefined;

function hostBootId(): string | null {
  if (cachedBootId !== undefined) {
    return cachedBootId;
  }
  try {
    cachedBootId = readFileSync("/proc/sys/kernel/random/boot_id", "utf8").trim() || null;
  } catch {
    cachedBootId = null;
  }
  return cachedBootId;
}

function isErrno(error: unknown, code: string): boolean {
  return error instanceof Error && "code" in error && error.code === code;
}

function expandHome(value: string): string {
  if (value === "~") {
    return homedir();
  }
  if (value.startsWith("~/")) {
    return join(homedir(), value.slice(2));
  }
  return value;
}

export function paseoHome(env: NodeJS.ProcessEnv = process.env): string {
  const configured = env.PASEO_HOME;
  return resolve(expandHome(configured && configured.length > 0 ? configured : "~/.paseo"));
}

function isCurrentBoot(record: { startedAt: string; bootId?: string }): boolean {
  const current = hostBootId();
  if (record.bootId && current) {
    return record.bootId === current;
  }
  const startedAt = Date.parse(record.startedAt);
  if (Number.isNaN(startedAt)) {
    return true;
  }
  return startedAt >= Date.now() - uptime() * 1000 - BOOT_CLOCK_SKEW_MS;
}

function isPidAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return isErrno(error, "EPERM");
  }
}

function isRecordAlive(record: { pid: number; startedAt: string; bootId?: string }): boolean {
  return isCurrentBoot(record) && isPidAlive(record.pid);
}

function parsePidRecord(raw: unknown): PidRecord | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return null;
  }
  const obj = raw as Record<string, unknown>;
  if (
    typeof obj.pid !== "number" ||
    !Number.isInteger(obj.pid) ||
    obj.pid <= 0 ||
    typeof obj.startedAt !== "string" ||
    (obj.listen !== null && typeof obj.listen !== "string")
  ) {
    return null;
  }
  if (obj.ownerEndpoint !== undefined && typeof obj.ownerEndpoint !== "string") {
    return null;
  }
  if (obj.serverId !== undefined && obj.serverId !== null && typeof obj.serverId !== "string") {
    return null;
  }
  if (obj.bootId !== undefined && typeof obj.bootId !== "string") {
    return null;
  }
  return {
    pid: obj.pid,
    startedAt: obj.startedAt,
    listen: obj.listen,
    ...(obj.serverId !== undefined ? { serverId: obj.serverId } : {}),
    ...(obj.ownerEndpoint ? { ownerEndpoint: obj.ownerEndpoint } : {}),
    ...(obj.bootId ? { bootId: obj.bootId } : {}),
  };
}

function parseWorkerOwnerRecord(raw: unknown): WorkerOwnerRecord | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return null;
  }
  const obj = raw as Record<string, unknown>;
  if (
    typeof obj.pid !== "number" ||
    !Number.isInteger(obj.pid) ||
    obj.pid <= 0 ||
    typeof obj.supervisorPid !== "number" ||
    !Number.isInteger(obj.supervisorPid) ||
    typeof obj.serverId !== "string" ||
    typeof obj.ownerEndpoint !== "string" ||
    obj.ownerEndpoint.length === 0 ||
    typeof obj.startedAt !== "string" ||
    (obj.bootId !== undefined && typeof obj.bootId !== "string")
  ) {
    return null;
  }
  return {
    pid: obj.pid,
    supervisorPid: obj.supervisorPid,
    serverId: obj.serverId,
    ownerEndpoint: obj.ownerEndpoint,
    startedAt: obj.startedAt,
    ...(obj.bootId ? { bootId: obj.bootId } : {}),
  };
}

// Paseo updates paseo.pid in place on heartbeats, so retry briefly on empty or
// half-written content instead of flaking on a concurrent write.
async function readPidRecord(home: string): Promise<PidRecord | null> {
  const pidPath = join(home, "paseo.pid");
  let lastError: unknown;
  let wasEmpty = false;
  for (let attempt = 0; attempt < PID_READ_ATTEMPTS; attempt += 1) {
    try {
      const content = await readFile(pidPath, "utf8");
      wasEmpty = content.length === 0;
      if (!wasEmpty) {
        const parsed = parsePidRecord(JSON.parse(content));
        if (parsed) {
          return parsed;
        }
        lastError = new Error("invalid paseo.pid shape");
      }
    } catch (error) {
      if (isErrno(error, "ENOENT")) {
        return null;
      }
      wasEmpty = false;
      lastError = error;
    }
    if (attempt + 1 < PID_READ_ATTEMPTS) {
      await sleep(PID_READ_RETRY_MS);
    }
  }
  if (wasEmpty) {
    return null;
  }
  const detail = lastError instanceof Error ? lastError.message : String(lastError);
  throw new Error(`cannot read Paseo daemon state at ${pidPath}: ${detail}`);
}

async function readWorkerOwnerEndpoint(home: string): Promise<WorkerOwnerRecord | null> {
  let content: string;
  try {
    content = await readFile(join(home, "worker-owner-endpoint.json"), "utf8");
  } catch (error) {
    if (isErrno(error, "ENOENT")) {
      return null;
    }
    throw error;
  }
  try {
    return parseWorkerOwnerRecord(JSON.parse(content));
  } catch {
    return null;
  }
}

async function readLiveDaemonState(home: string): Promise<PidRecord | null> {
  const record = await readPidRecord(home);
  if (!record || !isRecordAlive(record)) {
    return null;
  }
  if (!record.ownerEndpoint && record.listen && record.serverId) {
    const worker = await readWorkerOwnerEndpoint(home);
    if (
      worker &&
      worker.supervisorPid === record.pid &&
      worker.serverId === record.serverId &&
      isRecordAlive(worker)
    ) {
      return { ...record, ownerEndpoint: worker.ownerEndpoint };
    }
  }
  return record;
}

function primaryListenEndpoint(listen: string): string {
  const trimmed = listen.trim();
  if (
    trimmed.startsWith("unix://") ||
    trimmed.startsWith("pipe://") ||
    trimmed.startsWith("/") ||
    trimmed.startsWith("~") ||
    trimmed.startsWith("\\\\.\\pipe\\")
  ) {
    return trimmed;
  }
  return trimmed.split(",", 1)[0].trim();
}

function readLegacyLocalCredential(home: string): string | undefined {
  const credentialPath = join(home, "local-credential");
  try {
    const value = readFileSync(credentialPath, "utf8").trim();
    return value.length > 0 ? value : undefined;
  } catch (error) {
    if (isErrno(error, "ENOENT")) {
      return undefined;
    }
    const detail = error instanceof Error ? error.message : String(error);
    throw new Error(`cannot read ${credentialPath}: ${detail}`);
  }
}

export async function resolveLocalConnection(
  home: string,
  options: { env?: NodeJS.ProcessEnv; timeoutMs?: number } = {},
): Promise<LocalConnection> {
  const env = options.env ?? process.env;
  const deadline = Date.now() + (options.timeoutMs ?? DEFAULT_READY_TIMEOUT_MS);

  for (;;) {
    const state = await readLiveDaemonState(home);
    if (!state) {
      throw new Error(
        `Paseo daemon is not running for ${home} (no live paseo.pid). ` +
          `Start it with: paseo daemon start`,
      );
    }
    if (state.ownerEndpoint) {
      return { endpoint: state.ownerEndpoint, auth: "owner-ipc" };
    }
    if (state.listen && state.listen.trim().length > 0) {
      const endpoint = primaryListenEndpoint(state.listen);
      const password = env.PASEO_PASSWORD;
      if (password && password.length > 0) {
        return { endpoint, auth: "password", password };
      }
      const legacyLocalCredential = readLegacyLocalCredential(home);
      if (legacyLocalCredential) {
        return { endpoint, auth: "legacy-local-credential", legacyLocalCredential };
      }
      return { endpoint, auth: "none" };
    }
    if (Date.now() >= deadline) {
      throw new Error(
        `Paseo daemon PID ${state.pid} is running for ${home} but has not published an endpoint`,
      );
    }
    await sleep(READY_POLL_MS);
  }
}

export function formatConnectError(
  error: unknown,
  target: LocalConnection,
  home: string,
): Error {
  const message = error instanceof Error ? error.message : String(error);
  const authReason =
    getDaemonAuthFailureReason(error) ??
    (message === "Password required"
      ? "password_required"
      : message === "Incorrect password"
        ? "incorrect_password"
        : null);

  if (authReason === "password_required") {
    if (target.auth === "legacy-local-credential") {
      return new Error(
        `cannot authenticate to Paseo daemon at ${target.endpoint}: daemon requires a password ` +
          `and did not accept ${join(home, "local-credential")}; set PASEO_PASSWORD or restart ` +
          `the daemon to enable owner IPC`,
      );
    }
    if (target.auth === "none") {
      return new Error(
        `cannot authenticate to Paseo daemon at ${target.endpoint}: daemon requires a password ` +
          `(no ownerEndpoint in ${join(home, "paseo.pid")}, no PASEO_PASSWORD, and no ` +
          `${join(home, "local-credential")})`,
      );
    }
    return new Error(
      `cannot authenticate to Paseo daemon at ${target.endpoint}: daemon requires a password; ` +
        `set PASEO_PASSWORD`,
    );
  }

  if (authReason === "incorrect_password") {
    if (target.auth === "password") {
      return new Error(
        `cannot authenticate to Paseo daemon at ${target.endpoint}: daemon rejected PASEO_PASSWORD`,
      );
    }
    if (target.auth === "legacy-local-credential") {
      return new Error(
        `cannot authenticate to Paseo daemon at ${target.endpoint}: daemon rejected ` +
          `${join(home, "local-credential")}; set PASEO_PASSWORD or restart the daemon`,
      );
    }
    return new Error(
      `cannot authenticate to Paseo daemon at ${target.endpoint}: daemon rejected credentials`,
    );
  }

  return new Error(`cannot connect to Paseo daemon at ${target.endpoint}: ${message}`);
}
