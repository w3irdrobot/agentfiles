import assert from "node:assert/strict";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, it } from "node:test";
import { DaemonAuthenticationError } from "@getpaseo/client/internal/daemon-client";
import { formatConnectError, paseoHome, resolveLocalConnection } from "./connection.ts";

const tempDirs: string[] = [];

function makeTempHome(): string {
  const dir = mkdtempSync(join(tmpdir(), "capstan-paseo-test-"));
  tempDirs.push(dir);
  return dir;
}

function writeJson(dir: string, name: string, value: unknown): void {
  writeFileSync(join(dir, name), JSON.stringify(value));
}

function livePidRecord(overrides: Record<string, unknown> = {}) {
  return {
    pid: process.pid,
    startedAt: new Date().toISOString(),
    hostname: "test-host",
    uid: 1000,
    listen: "100.70.144.22:6767",
    serverId: "srv_test123",
    ...overrides,
  };
}

afterEach(() => {
  for (const dir of tempDirs.splice(0)) {
    rmSync(dir, { recursive: true, force: true });
  }
});

describe("paseoHome", () => {
  it("defaults to ~/.paseo and expands leading tilde", () => {
    assert.equal(paseoHome({}), join(homedir(), ".paseo"));
    assert.equal(paseoHome({ PASEO_HOME: "~/custom-paseo" }), join(homedir(), "custom-paseo"));
    assert.equal(paseoHome({ PASEO_HOME: "/tmp/paseo-home" }), "/tmp/paseo-home");
  });
});

describe("resolveLocalConnection", () => {
  it("prefers ownerEndpoint from paseo.pid without password or legacy credential", async () => {
    const home = makeTempHome();
    const sock = "/run/user/1000/paseo/owner-abc.sock";
    writeJson(home, "paseo.pid", livePidRecord({ ownerEndpoint: sock }));
    writeFileSync(join(home, "local-credential"), "legacy-token\n");

    const conn = await resolveLocalConnection(home, { env: { PASEO_PASSWORD: "secret" } });
    assert.deepEqual(conn, { endpoint: sock, auth: "owner-ipc" });
  });

  it("overlays ownerEndpoint from matching live worker-owner-endpoint.json", async () => {
    const home = makeTempHome();
    const sock = "/run/user/1000/paseo/owner-worker.sock";
    writeJson(home, "paseo.pid", livePidRecord());
    writeJson(home, "worker-owner-endpoint.json", {
      pid: process.pid,
      supervisorPid: process.pid,
      serverId: "srv_test123",
      ownerEndpoint: sock,
      startedAt: new Date().toISOString(),
    });

    const conn = await resolveLocalConnection(home, { env: {} });
    assert.deepEqual(conn, { endpoint: sock, auth: "owner-ipc" });
  });

  it("ignores worker-owner-endpoint.json when supervisorPid or serverId does not match", async () => {
    const home = makeTempHome();
    writeJson(home, "paseo.pid", livePidRecord());
    writeJson(home, "worker-owner-endpoint.json", {
      pid: process.pid,
      supervisorPid: process.pid + 1,
      serverId: "srv_test123",
      ownerEndpoint: "/tmp/wrong.sock",
      startedAt: new Date().toISOString(),
    });

    const conn = await resolveLocalConnection(home, { env: {} });
    assert.deepEqual(conn, { endpoint: "100.70.144.22:6767", auth: "none" });
  });

  it("uses PASEO_PASSWORD over legacy local-credential when ownerEndpoint is absent", async () => {
    const home = makeTempHome();
    writeJson(home, "paseo.pid", livePidRecord());
    writeFileSync(join(home, "local-credential"), "legacy-token\n");

    const conn = await resolveLocalConnection(home, { env: { PASEO_PASSWORD: "pw" } });
    assert.deepEqual(conn, {
      endpoint: "100.70.144.22:6767",
      auth: "password",
      password: "pw",
    });
  });

  it("falls back to legacy local-credential only when present", async () => {
    const home = makeTempHome();
    writeJson(home, "paseo.pid", livePidRecord());
    writeFileSync(join(home, "local-credential"), "  legacy-token  \n");

    const conn = await resolveLocalConnection(home, { env: {} });
    assert.deepEqual(conn, {
      endpoint: "100.70.144.22:6767",
      auth: "legacy-local-credential",
      legacyLocalCredential: "legacy-token",
    });
  });

  it("returns auth none instead of throwing ENOENT when local-credential is absent", async () => {
    const home = makeTempHome();
    writeJson(home, "paseo.pid", livePidRecord({ listen: "127.0.0.1:6767,100.70.144.22:6767" }));

    const conn = await resolveLocalConnection(home, { env: {} });
    assert.deepEqual(conn, { endpoint: "127.0.0.1:6767", auth: "none" });
  });

  it("fails clearly when paseo.pid is missing", async () => {
    const home = makeTempHome();
    await assert.rejects(
      () => resolveLocalConnection(home, { env: {} }),
      /Paseo daemon is not running/,
    );
  });

  it("fails clearly when paseo.pid is stale from an earlier boot", async () => {
    const home = makeTempHome();
    writeJson(
      home,
      "paseo.pid",
      livePidRecord({ startedAt: "2000-01-01T00:00:00.000Z" }),
    );
    await assert.rejects(
      () => resolveLocalConnection(home, { env: {} }),
      /Paseo daemon is not running/,
    );
  });

  it("times out clearly when daemon is alive but has not published an endpoint", async () => {
    const home = makeTempHome();
    writeJson(home, "paseo.pid", livePidRecord({ listen: null }));
    await assert.rejects(
      () => resolveLocalConnection(home, { env: {}, timeoutMs: 50 }),
      /has not published an endpoint/,
    );
  });
});

describe("formatConnectError", () => {
  const home = "/home/test/.paseo";

  it("explains missing credentials on password_required without ENOENT", () => {
    const err = formatConnectError(
      new DaemonAuthenticationError("password_required"),
      { endpoint: "100.70.144.22:6767", auth: "none" },
      home,
    );
    assert.match(err.message, /cannot authenticate to Paseo daemon at 100\.70\.144\.22:6767/);
    assert.match(err.message, /no ownerEndpoint/);
    assert.match(err.message, /PASEO_PASSWORD/);
  });

  it("explains rejected PASEO_PASSWORD on incorrect_password", () => {
    const err = formatConnectError(
      new DaemonAuthenticationError("incorrect_password"),
      { endpoint: "100.70.144.22:6767", auth: "password", password: "bad" },
      home,
    );
    assert.match(err.message, /daemon rejected PASEO_PASSWORD/);
  });

  it("explains rejected legacy local-credential", () => {
    const err = formatConnectError(
      new DaemonAuthenticationError("incorrect_password"),
      {
        endpoint: "100.70.144.22:6767",
        auth: "legacy-local-credential",
        legacyLocalCredential: "old",
      },
      home,
    );
    assert.match(err.message, /daemon rejected .*local-credential/);
  });

  it("includes endpoint on transport failures", () => {
    const err = formatConnectError(
      new Error("connect ECONNREFUSED"),
      { endpoint: "/run/user/1000/paseo/owner.sock", auth: "owner-ipc" },
      home,
    );
    assert.match(err.message, /cannot connect to Paseo daemon at \/run\/user\/1000\/paseo\/owner\.sock: connect ECONNREFUSED/);
  });
});
