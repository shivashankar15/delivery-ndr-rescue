const SAFE_SEGMENT_PATTERN = /^(?!\.\.?$)[^\\/]+$/;

export type ProxyPrefix = "ops" | "chat";

function getBackendInternalUrl(): string {
  const raw = (
    process.env.BACKEND_INTERNAL_URL ||
    process.env.NEXT_PUBLIC_API_BASE_URL ||
    "http://localhost:8000"
  )
    .trim()
    .replace(/\/+$/, "");
  if (!/^https?:\/\//i.test(raw)) {
    return `http://${raw}`;
  }
  return raw;
}

function jsonError(status: number, detail: string): Response {
  return new Response(JSON.stringify({ detail }), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function validateAndEncodePath(segments: string[]): string | null {
  if (!Array.isArray(segments) || segments.length === 0) {
    return "";
  }
  const encoded: string[] = [];
  for (const rawSeg of segments) {
    let decoded = rawSeg;
    try {
      decoded = decodeURIComponent(rawSeg);
    } catch {
      return null;
    }
    if (
      !rawSeg ||
      !SAFE_SEGMENT_PATTERN.test(rawSeg) ||
      !SAFE_SEGMENT_PATTERN.test(decoded)
    ) {
      return null;
    }
    encoded.push(encodeURIComponent(decoded));
  }
  return encoded.join("/");
}

export async function proxyBackendRequest(
  req: Request,
  prefix: ProxyPrefix,
  pathSegments: string[],
  fetchImpl: typeof fetch = fetch
): Promise<Response> {
  if (typeof window !== "undefined") {
    throw new Error("server-proxy must never execute in the browser");
  }
  if (prefix !== "ops" && prefix !== "chat") {
    return jsonError(400, "Unsupported proxy route prefix");
  }

  const encodedPath = validateAndEncodePath(pathSegments);
  if (encodedPath === null) {
    return jsonError(400, "Invalid path segment");
  }

  let targetUrl: string;
  let parsedTargetHost = "";
  let parsedTargetPath = "";
  try {
    const reqUrl = new URL(req.url);
    const baseUrl = getBackendInternalUrl();
    const suffix = encodedPath ? `/${encodedPath}` : "";
    targetUrl = `${baseUrl}/api/${prefix}${suffix}${reqUrl.search}`;
    const parsedTarget = new URL(targetUrl);
    parsedTargetHost = parsedTarget.host;
    parsedTargetPath = parsedTarget.pathname;
  } catch {
    return jsonError(502, "Upstream backend service unavailable");
  }

  const outboundHeaders = new Headers();
  const contentType = req.headers.get("content-type");
  if (contentType) {
    outboundHeaders.set("Content-Type", contentType);
  } else if (req.method !== "GET" && req.method !== "HEAD") {
    outboundHeaders.set("Content-Type", "application/json");
  }

  const forwardedFor = req.headers.get("x-forwarded-for");
  if (forwardedFor) {
    outboundHeaders.set("X-Forwarded-For", forwardedFor);
  }

  if (prefix === "ops") {
    const serverOpsKey = (process.env.OPS_API_KEY ?? "").trim();
    if (serverOpsKey) {
      outboundHeaders.set("X-Ops-Key", serverOpsKey);
    }
  }

  let body: ArrayBuffer | undefined;
  if (req.method !== "GET" && req.method !== "HEAD") {
    const rawBody = await req.arrayBuffer();
    if (rawBody.byteLength > 0) {
      body = rawBody;
    }
  }

  let upstreamResp: Response;
  try {
    upstreamResp = await fetchImpl(targetUrl, {
      method: req.method,
      headers: outboundHeaders,
      body,
      cache: "no-store",
      signal: AbortSignal.timeout(30_000),
    });
  } catch (err) {
    const errObj = err as Error & { cause?: { code?: string; message?: string } };
    console.error(
      "[server-proxy] upstream backend request failed",
      JSON.stringify({
        prefix,
        targetHost: parsedTargetHost,
        path: parsedTargetPath,
        errorName: errObj?.name ?? "UnknownError",
        errorCode: errObj?.cause?.code ?? null,
      })
    );
    return jsonError(502, "Upstream backend service unavailable");
  }

  const respHeaders = new Headers();
  const upstreamType = upstreamResp.headers.get("content-type");
  if (upstreamType) {
    respHeaders.set("Content-Type", upstreamType);
  }
  const retryAfter = upstreamResp.headers.get("retry-after");
  if (retryAfter) {
    respHeaders.set("Retry-After", retryAfter);
  }
  respHeaders.set("Cache-Control", "no-store");

  return new Response(upstreamResp.body, {
    status: upstreamResp.status,
    headers: respHeaders,
  });
}
