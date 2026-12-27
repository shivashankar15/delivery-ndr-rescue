import { proxyBackendRequest } from "@/lib/server-proxy";

export const dynamic = "force-dynamic";

type RouteContext = {
  params: Promise<{ path: string[] }>;
};

async function handle(req: Request, context: RouteContext): Promise<Response> {
  const { path } = await context.params;
  return proxyBackendRequest(req, "ops", path);
}

export const GET = handle;
export const POST = handle;
export const PUT = handle;
export const PATCH = handle;
export const DELETE = handle;
