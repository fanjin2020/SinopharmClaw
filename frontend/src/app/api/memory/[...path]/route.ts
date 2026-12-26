import type { NextRequest } from "next/server";

import { gatewaySegment } from "@/core/api/gateway-path";
import { gatewayProxyFetch } from "@/core/api/gateway-relative";

const BACKEND_BASE_URL =
  process.env.NEXT_PUBLIC_BACKEND_BASE_URL ?? "http://127.0.0.1:8001";

async function proxyRequest(request: NextRequest, pathname: string) {
  const headers = new Headers(request.headers);
  headers.delete("host");
  headers.delete("connection");
  headers.delete("content-length");

  const hasBody = !["GET", "HEAD"].includes(request.method);
  const response = await gatewayProxyFetch(
    BACKEND_BASE_URL,
    pathname + request.nextUrl.search,
    {
      method: request.method,
      headers,
      body: hasBody ? await request.arrayBuffer() : undefined,
    },
  );

  return new Response(await response.arrayBuffer(), {
    status: response.status,
    headers: response.headers,
  });
}

export async function GET(
  request: NextRequest,
  { params }: { params: Promise<{ path: string[] }> },
) {
  return proxyRequest(
    request,
    `/api/memory/${(await params).path.map(gatewaySegment).join("/")}`,
  );
}

export async function POST(
  request: NextRequest,
  { params }: { params: Promise<{ path: string[] }> },
) {
  return proxyRequest(
    request,
    `/api/memory/${(await params).path.map(gatewaySegment).join("/")}`,
  );
}

export async function DELETE(
  request: NextRequest,
  { params }: { params: Promise<{ path: string[] }> },
) {
  return proxyRequest(
    request,
    `/api/memory/${(await params).path.map(gatewaySegment).join("/")}`,
  );
}

export async function PATCH(
  request: NextRequest,
  { params }: { params: Promise<{ path: string[] }> },
) {
  return proxyRequest(
    request,
    `/api/memory/${(await params).path.map(gatewaySegment).join("/")}`,
  );
}
