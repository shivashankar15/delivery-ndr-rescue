import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const FRONTEND_ROOT = path.resolve(import.meta.dirname, "..");

function readFrontend(relPath) {
  return fs.readFileSync(path.join(FRONTEND_ROOT, relPath), "utf8");
}

test("all required operations console and customer chat pages exist", () => {
  const requiredPages = [
    "app/page.tsx",
    "app/shipments/page.tsx",
    "app/shipments/[awb]/page.tsx",
    "app/conversations/page.tsx",
    "app/conversations/[id]/page.tsx",
    "app/brands/page.tsx",
    "app/chat/page.tsx",
  ];
  for (const rel of requiredPages) {
    assert.equal(
      fs.existsSync(path.join(FRONTEND_ROOT, rel)),
      true,
      `Missing expected route page: ${rel}`
    );
  }
});

test("customer web chat routes are decoupled from /api/ops/* admin credentials", () => {
  const apiTs = readFrontend("lib/api.ts");
  assert.match(apiTs, /"\/api\/chat\/start"/);
  assert.match(apiTs, /`\/api\/chat\/\$\{encodeURIComponent\(conversationId\)\}`/);
  assert.match(
    apiTs,
    /`\/api\/chat\/\$\{encodeURIComponent\(conversationId\)\}\/messages`/
  );

  const chatPage = readFrontend("app/chat/page.tsx");
  assert.match(chatPage, /fetchCustomerChatSession/);
  assert.doesNotMatch(chatPage, /fetchConversationDetail/);
  assert.match(chatPage, /pendingMessage/);
  assert.match(chatPage, /refetchInterval:\s*sending\s*\?\s*false\s*:\s*3000/);

  const typesTs = readFrontend("types/index.ts");
  assert.match(typesTs, /"kn"/);

  const badgeTsx = readFrontend("components/StatusBadge.tsx");
  assert.match(badgeTsx, /kn:\s*"Kannada"/);
});

test("ops API routes stay intact without hardcoded secrets in frontend source", () => {
  const apiTs = readFrontend("lib/api.ts");
  const expectedOpsPaths = [
    "/api/ops/metrics",
    "/api/ops/shipments",
    "/api/ops/conversations",
    "/api/ops/brands",
  ];
  for (const p of expectedOpsPaths) {
    assert.equal(apiTs.includes(p), true, `Missing ops API path: ${p}`);
  }
  assert.doesNotMatch(apiTs, /AIza[0-9A-Za-z_-]{20,}|tms_live_|sk-[A-Za-z0-9]{20,}/);
});

test("Next.js standalone output and 0.0.0.0 binding are configured for Docker/Railway", () => {
  const nextConfig = readFrontend("next.config.ts");
  assert.match(nextConfig, /output:\s*["']standalone["']/);

  const dockerfile = readFrontend("Dockerfile");
  assert.match(dockerfile, /ENV\s+HOSTNAME=["']?0\.0\.0\.0["']?/);
  assert.match(dockerfile, /CMD\s+\["node",\s*"server\.js"\]/);
});
