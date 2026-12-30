import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, clearPendingMutations, configureMutationIdentity, configureTokenProvider, idempotentMutation, invalidateSessionRequests, operationResource } from "./api";

const pending = new Map<string, string>();
const storage = {
  getItem: (key: string) => pending.get(key) ?? null,
  setItem: (key: string, value: string) => pending.set(key, value),
  removeItem: (key: string) => pending.delete(key),
};
beforeEach(() => {
  pending.clear();
  vi.stubGlobal("sessionStorage", storage);
  configureMutationIdentity("issuer:fixture/client:fixture/actor:1");
  configureTokenProvider(async () => "opaque-test-token");
});
afterEach(() => { invalidateSessionRequests(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

function response(status: number, body: unknown = { job_ref: "job:1" }) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}
function key(mock: ReturnType<typeof vi.fn>, call: number) {
  return new Headers(mock.mock.calls[call][1].headers).get("Idempotency-Key");
}
describe("allocated resource evidence reads", () => {
  it("keeps legacy requests unchanged and binds allocated requests to exact composite coordinates", async () => {
    const fetcher = vi.fn().mockImplementation(async () => response(200, {}));
    vi.stubGlobal("fetch", fetcher);
    await operationResource("resource:legacy");
    await operationResource("resource:allocated", "application:enterprise:app", "environment:prod");
    const legacy = new URL(fetcher.mock.calls[0][0], "https://console.example");
    const allocated = new URL(fetcher.mock.calls[1][0], "https://console.example");
    expect(legacy.search).toBe("");
    expect(allocated.searchParams.get("application_ref")).toBe("application:enterprise:app");
    expect(allocated.searchParams.get("environment")).toBe("environment:prod");
    expect(() => operationResource("resource:allocated", "application:enterprise:app")).toThrow(/both/);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });
});
describe("shared principal-bound request admission", () => {
  function deferred<T>() {
    let resolve!: (value: T) => void;
    const promise = new Promise<T>(done => { resolve = done; });
    return { promise, resolve };
  }
  it("blocks held-token and queued mutations when the principal changes, without dispatch or replay", async () => {
    const token = deferred<string>();
    configureTokenProvider(() => token.promise);
    const fetcher = vi.fn().mockResolvedValue(response(200));
    vi.stubGlobal("fetch", fetcher);
    const first = api("/v1/private").catch(error => error);
    await Promise.resolve();
    const queued = idempotentMutation("/v1/work", { value: 1 }).catch(error => error);
    configureMutationIdentity("issuer:fixture/client:fixture/actor:2");
    token.resolve("old-principal-token");
    expect(await first).toBeInstanceOf(Error);
    expect(await queued).toBeInstanceOf(Error);
    await Promise.resolve();
    expect(fetcher).not.toHaveBeenCalled();
  });
  it("takes current credentials at dispatch and handles Headers without accepting stale auth overrides", async () => {
    const fetcher = vi.fn().mockResolvedValue(response(200));
    vi.stubGlobal("fetch", fetcher);
    await api("/v1/private", { headers: new Headers({ Authorization: "Bearer stale", "X-AIGP-Subject": "old", "Idempotency-Key": "retained" }) });
    const headers = new Headers(fetcher.mock.calls[0][1].headers);
    expect(headers.get("Authorization")).toBe("Bearer opaque-test-token");
    expect(headers.get("X-AIGP-Subject")).toBeNull();
    expect(headers.get("Idempotency-Key")).toBe("retained");
  });
  it("releases an aborted active read even when fetch is held, with no late stale result", async () => {
    const held = deferred<Response>(), abort = new AbortController();
    const fetcher = vi.fn().mockReturnValueOnce(held.promise).mockResolvedValue(response(200, { fresh: true }));
    vi.stubGlobal("fetch", fetcher);
    const first = api("/v1/held", { signal: abort.signal }).catch(error => error);
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
    const next = api("/v1/next");
    abort.abort();
    expect(await first).toBeInstanceOf(Error);
    expect(await next).toEqual({ fresh: true });
    held.resolve(response(200, { old: true }));
    await Promise.resolve();
    expect(fetcher).toHaveBeenCalledTimes(2);
  });
  it("captures mutation bytes before hashing and preserves unknown keys without automatic sends", async () => {
    const body = { value: 1 };
    const fetcher = vi.fn().mockRejectedValue(new TypeError("Unknown delivery"));
    vi.stubGlobal("fetch", fetcher);
    const request = idempotentMutation("/v1/work", body);
    body.value = 2;
    await expect(request).rejects.toThrow("Unknown delivery");
    expect(fetcher.mock.calls[0][1].body).toBe('{"value":1}');
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(pending.size).toBe(1);
  });
});
describe("durable request retries", () => {
  it("retries the same PATCH with its original key and separates POST and PUT commands", async () => {
    const fetcher = vi.fn().mockResolvedValueOnce(response(503)).mockImplementation(async () => response(202));
    vi.stubGlobal("fetch", fetcher);
    await expect(idempotentMutation("/v1/draft", { expected_revision: 1 }, undefined, "PATCH")).rejects.toThrow();
    await idempotentMutation("/v1/draft", { expected_revision: 1 }, undefined, "PUT");
    await idempotentMutation("/v1/draft", { expected_revision: 1 }, undefined, "PATCH");
    expect(fetcher.mock.calls.map(call => call[1].method)).toEqual(["PATCH", "PUT", "PATCH"]);
    expect(key(fetcher, 0)).not.toBe(key(fetcher, 1));
    expect(key(fetcher, 0)).toBe(key(fetcher, 2));
  });
  it.each([503, 500, 409])("reuses the exact key after an uncertain %s response", async status => {
    const fetcher = vi.fn().mockResolvedValueOnce(response(status, { detail: "Unconfirmed" })).mockImplementation(async () => response(202));
    vi.stubGlobal("fetch", fetcher);
    await expect(idempotentMutation("/v1/work", { value: 1 })).rejects.toThrow("Unconfirmed");
    const serialized = JSON.stringify(Array.from(pending.values()));
    expect(serialized).not.toContain("opaque-test-token");
    expect(serialized).not.toContain("value");
    await idempotentMutation("/v1/work", { value: 1 });
    expect(key(fetcher, 1)).toBe(key(fetcher, 0));
    expect(pending.size).toBe(0);
    await idempotentMutation("/v1/work", { value: 1 });
    expect(key(fetcher, 2)).not.toBe(key(fetcher, 0));
  });
  it("retains the key after a network failure and changes it for new input or identity", async () => {
    const fetcher = vi.fn().mockRejectedValueOnce(new TypeError("Network failed")).mockImplementation(async () => response(202));
    vi.stubGlobal("fetch", fetcher);
    await expect(idempotentMutation("/v1/work", { value: 1 }, { version: 1 })).rejects.toThrow();
    await idempotentMutation("/v1/work", { value: 1 }, { version: 1 });
    expect(key(fetcher, 1)).toBe(key(fetcher, 0));
    await idempotentMutation("/v1/work", { value: 1 }, { version: 2 });
    expect(key(fetcher, 2)).not.toBe(key(fetcher, 0));
    configureMutationIdentity("actor:2");
    await idempotentMutation("/v1/work", { value: 1 }, { version: 1 });
    expect(key(fetcher, 3)).not.toBe(key(fetcher, 0));
  });
  it("forgets definitive rejection and clears persisted keys on sign-out", async () => {
    const fetcher = vi.fn().mockResolvedValueOnce(response(422, { detail: "Invalid" })).mockImplementation(async () => response(503));
    vi.stubGlobal("fetch", fetcher);
    await expect(idempotentMutation("/v1/work", {})).rejects.toThrow("Invalid");
    expect(pending.size).toBe(0);
    await expect(idempotentMutation("/v1/work", {})).rejects.toThrow();
    expect(key(fetcher, 1)).not.toBe(key(fetcher, 0));
    // Object.keys mirrors Web Storage enumerable keys in a browser.
    vi.stubGlobal("sessionStorage", Object.assign(storage, Object.fromEntries(pending)));
    clearPendingMutations();
    expect(pending.size).toBe(0);
  });
});
