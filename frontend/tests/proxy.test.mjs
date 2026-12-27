import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";

import { proxyBackendRequest } from "../lib/server-proxy.ts";

const FRONTEND_ROOT = path.resolve(import.meta.dirname, "..");

function walkFiles(dir) {
  const results = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name === "node_modules" || entry.name === ".next") continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...walkFiles(full));
    } else if (/\.(ts|tsx|js|jsx|mjs)$/.test(entry.name)) {
      results.push(full);
    }
  }
  return results;
}

test("proxy forwards /api/ops/* to BACKEND_INTERNAL_URL with server-only X-Ops-Key", async () => {
  const prevUrl = process.env.BACKEND_INTERNAL_URL;
  const prevKey = process.env.OPS_API_KEY;
  process.env.BACKEND_INTERNAL_URL = "http://backend.railway.internal:8000/";
  process.env.OPS_API_KEY = "super-secret-ops-key-123";

  let capturedUrl = "";
  let capturedInit = null;
  const mockFetch = async (url, init) => {
    capturedUrl = String(url);
    capturedInit = init;
    return new Response(JSON.stringify({ total_ndr_shipments: 4 }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };

  try {
    const req = new Request(
      "https://frontend.example.com/api/ops/shipments?page=2&search_awb=DLV100",
      { method: "GET", headers: { "X-Forwarded-For": "203.0.113.10" } }
    );
    const resp = await proxyBackendRequest(req, "ops", ["shipments"], mockFetch);
    assert.equal(resp.status, 200);
    assert.equal(
      capturedUrl,
      "http://backend.railway.internal:8000/api/ops/shipments?page=2&search_awb=DLV100"
    );
    assert.equal(capturedInit.method, "GET");
    assert.equal(capturedInit.headers.get("X-Ops-Key"), "super-secret-ops-key-123");
    assert.equal(capturedInit.headers.get("X-Forwarded-For"), "203.0.113.10");
    assert.deepEqual(await resp.json(), { total_ndr_shipments: 4 });
  } finally {
    if (prevUrl === undefined) delete process.env.BACKEND_INTERNAL_URL;
    else process.env.BACKEND_INTERNAL_URL = prevUrl;
    if (prevKey === undefined) delete process.env.OPS_API_KEY;
    else process.env.OPS_API_KEY = prevKey;
  }
});

test("proxy forwards POST body on /api/chat/* WITHOUT ever attaching OPS_API_KEY", async () => {
  const prevUrl = process.env.BACKEND_INTERNAL_URL;
  const prevKey = process.env.OPS_API_KEY;
  process.env.BACKEND_INTERNAL_URL = "http://backend.railway.internal:8000";
  process.env.OPS_API_KEY = "super-secret-ops-key-123";

  let capturedUrl = "";
  let capturedInit = null;
  const mockFetch = async (url, init) => {
    capturedUrl = String(url);
    capturedInit = init;
    return new Response(JSON.stringify({ conversation_id: "cid-1" }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };

  try {
    const req = new Request("https://frontend.example.com/api/chat/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ awb: "DLV100" }),
    });
    const resp = await proxyBackendRequest(req, "chat", ["start"], mockFetch);
    assert.equal(resp.status, 200);
    assert.equal(capturedUrl, "http://backend.railway.internal:8000/api/chat/start");
    assert.equal(capturedInit.method, "POST");
    assert.equal(capturedInit.headers.get("X-Ops-Key"), null);
    const forwardedBody = new TextDecoder().decode(capturedInit.body);
    assert.equal(forwardedBody, '{"awb":"DLV100"}');
  } finally {
    if (prevUrl === undefined) delete process.env.BACKEND_INTERNAL_URL;
    else process.env.BACKEND_INTERNAL_URL = prevUrl;
    if (prevKey === undefined) delete process.env.OPS_API_KEY;
    else process.env.OPS_API_KEY = prevKey;
  }
});

test("proxy preserves upstream error status & Retry-After and sanitizes 502 network failures", async () => {
  const prevUrl = process.env.BACKEND_INTERNAL_URL;
  const prevKey = process.env.OPS_API_KEY;
  process.env.BACKEND_INTERNAL_URL = "http://backend.railway.internal:8000";
  process.env.OPS_API_KEY = "secret-must-never-leak";

  try {
    const req429 = new Request("https://frontend.example.com/api/chat/start", {
      method: "POST",
      body: JSON.stringify({ awb: "DLV1" }),
    });
    const resp429 = await proxyBackendRequest(req429, "chat", ["start"], async () => {
      return new Response(JSON.stringify({ detail: "Too many chat requests" }), {
        status: 429,
        headers: { "Content-Type": "application/json", "Retry-After": "12" },
      });
    });
    assert.equal(resp429.status, 429);
    assert.equal(resp429.headers.get("Retry-After"), "12");

    const req502 = new Request("https://frontend.example.com/api/ops/metrics");
    const resp502 = await proxyBackendRequest(req502, "ops", ["metrics"], async () => {
      throw new Error("ECONNREFUSED secret-must-never-leak http://backend.railway.internal:8000");
    });
    assert.equal(resp502.status, 502);
    const bodyText = await resp502.text();
    assert.doesNotMatch(bodyText, /secret-must-never-leak|railway\.internal/);
    assert.deepEqual(JSON.parse(bodyText), {
      detail: "Upstream backend service unavailable",
    });

    const respBadPath = await proxyBackendRequest(
      new Request("https://frontend.example.com/api/ops/.."),
      "ops",
      ["..", "etc"],
      async () => new Response("nope")
    );
    assert.equal(respBadPath.status, 400);
  } finally {
    if (prevUrl === undefined) delete process.env.BACKEND_INTERNAL_URL;
    else process.env.BACKEND_INTERNAL_URL = prevUrl;
    if (prevKey === undefined) delete process.env.OPS_API_KEY;
    else process.env.OPS_API_KEY = prevKey;
  }
});

test("proxy normalizes missing scheme, logs sanitized ECONNREFUSED diagnostics, and reaches dual-stack backend over IPv6/IPv4", async () => {
  const prevUrl = process.env.BACKEND_INTERNAL_URL;
  const prevKey = process.env.OPS_API_KEY;
  const prevError = console.error;
  const logged = [];
  console.error = (...args) => logged.push(args.join(" "));

  try {
    // 1. Missing http:// scheme normalizes cleanly
    process.env.BACKEND_INTERNAL_URL = "delivery-ndr-rescue.railway.internal:8000";
    process.env.OPS_API_KEY = "super-secret-ops-token";

    let capturedUrl = "";
    const okResp = await proxyBackendRequest(
      new Request("https://deliveryndrrescue.up.railway.app/api/ops/metrics"),
      "ops",
      ["metrics"],
      async (url) => {
        capturedUrl = String(url);
        return new Response("{}", { status: 200 });
      }
    );
    assert.equal(okResp.status, 200);
    assert.equal(
      capturedUrl,
      "http://delivery-ndr-rescue.railway.internal:8000/api/ops/metrics"
    );

    // 2. IPv6 ECONNREFUSED failure returns 502 and logs errorCode/host WITHOUT leaking OPS_API_KEY
    const errWithCause = Object.assign(new TypeError("fetch failed"), {
      cause: Object.assign(new Error("connect ECONNREFUSED fd12::1:8000"), {
        code: "ECONNREFUSED",
      }),
    });
    const resp502 = await proxyBackendRequest(
      new Request("https://deliveryndrrescue.up.railway.app/api/ops/metrics"),
      "ops",
      ["metrics"],
      async () => {
        throw errWithCause;
      }
    );
    assert.equal(resp502.status, 502);
    assert.deepEqual(await resp502.json(), {
      detail: "Upstream backend service unavailable",
    });
    assert.equal(logged.length, 1);
    assert.match(logged[0], /ECONNREFUSED/);
    assert.match(logged[0], /delivery-ndr-rescue\.railway\.internal:8000/);
    assert.doesNotMatch(logged[0], /super-secret-ops-token/);

    // 3. Real socket roundtrip over IPv6 loopback [::1] verifies Node fetch + proxy end-to-end
    const srv = http.createServer((req, res) => {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          path: req.url,
          opsKeyHeader: req.headers["x-ops-key"] ?? null,
        })
      );
    });
    await new Promise((resolve) => srv.listen(0, "::1", resolve));
    const addr = srv.address();
    process.env.BACKEND_INTERNAL_URL = `http://[::1]:${addr.port}`;
    try {
      const liveResp = await proxyBackendRequest(
        new Request("https://deliveryndrrescue.up.railway.app/api/ops/metrics"),
        "ops",
        ["metrics"]
      );
      assert.equal(liveResp.status, 200);
      assert.deepEqual(await liveResp.json(), {
        path: "/api/ops/metrics",
        opsKeyHeader: "super-secret-ops-token",
      });
    } finally {
      await new Promise((resolve) => srv.close(resolve));
    }
  } finally {
    console.error = prevError;
    if (prevUrl === undefined) delete process.env.BACKEND_INTERNAL_URL;
    else process.env.BACKEND_INTERNAL_URL = prevUrl;
    if (prevKey === undefined) delete process.env.OPS_API_KEY;
    else process.env.OPS_API_KEY = prevKey;
  }
});

test("no NEXT_PUBLIC_OPS_API_KEY or OPS_API_KEY exposure exists in browser client code", () => {
  const dirsToScan = ["app", "components", "lib"].map((d) =>
    path.join(FRONTEND_ROOT, d)
  );
  for (const dir of dirsToScan) {
    for (const file of walkFiles(dir)) {
      const content = fs.readFileSync(file, "utf8");
      assert.doesNotMatch(
        content,
        /NEXT_PUBLIC_OPS_API_KEY/,
        `Forbidden NEXT_PUBLIC_OPS_API_KEY found in ${file}`
      );
      if (file.endsWith(`${path.sep}lib${path.sep}api.ts`)) {
        assert.doesNotMatch(content, /OPS_API_KEY/);
        assert.doesNotMatch(content, /localhost:8000/);
      }
      if (!file.endsWith(`server-proxy.ts`) && !file.includes(`${path.sep}api${path.sep}`)) {
        assert.doesNotMatch(
          content,
          /OPS_API_KEY|BACKEND_INTERNAL_URL|server-proxy/,
          `Server secret or proxy module referenced in client file ${file}`
        );
      }
    }
  }
});
