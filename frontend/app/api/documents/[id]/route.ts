import { NextRequest, NextResponse } from "next/server";
import { cookies } from "next/headers";
import { SESSION_COOKIE, USER_HEADER, verifySession } from "../../../../lib/auth";
import { backendUrl } from "../../../../lib/backend";

export const runtime = "nodejs";

// Delete one of the signed-in user's documents: search index, stored file and list entry.
export async function DELETE(_request: NextRequest, { params }: RouteContext<"/api/documents/[id]">) {
  const userId = await verifySession((await cookies()).get(SESSION_COOKIE)?.value);
  if (!userId) {
    return NextResponse.json({ detail: "Please sign in again." }, { status: 401 });
  }
  const secret = process.env.DOCLENS_SESSION_SECRET;
  if (!secret) {
    return NextResponse.json({ detail: "Server authentication is not configured." }, { status: 503 });
  }
  const { id } = await params;
  if (!/^[0-9a-f-]{36}$/.test(id)) {
    return NextResponse.json({ detail: "Document not found." }, { status: 404 });
  }
  try {
    const response = await fetch(backendUrl(`/documents/${id}`), {
      method: "DELETE",
      headers: { "X-DocLens-Internal-Key": secret, [USER_HEADER]: userId },
      cache: "no-store",
      signal: AbortSignal.timeout(30000),
    });
    if (response.status === 204) return new NextResponse(null, { status: 204 });
    return NextResponse.json(await response.json(), { status: response.status });
  } catch {
    return NextResponse.json({ detail: "Unable to contact the document service." }, { status: 502 });
  }
}
