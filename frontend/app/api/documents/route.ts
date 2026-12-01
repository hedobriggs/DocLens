import { NextResponse } from "next/server";
import { cookies } from "next/headers";
import { SESSION_COOKIE, USER_HEADER, verifySession } from "../../../lib/auth";

export const runtime = "nodejs";

// The signed-in user's documents with their processing status and progress.
export async function GET() {
  const userId = await verifySession((await cookies()).get(SESSION_COOKIE)?.value);
  if (!userId) {
    return NextResponse.json({ detail: "Please sign in again." }, { status: 401 });
  }
  const secret = process.env.DOCLENS_SESSION_SECRET;
  if (!secret) {
    return NextResponse.json({ detail: "Server authentication is not configured." }, { status: 503 });
  }
  try {
    const response = await fetch("http://backend:8000/documents", {
      headers: { "X-DocLens-Internal-Key": secret, [USER_HEADER]: userId },
      cache: "no-store",
      signal: AbortSignal.timeout(10000),
    });
    return NextResponse.json(await response.json(), { status: response.status });
  } catch {
    return NextResponse.json({ detail: "Unable to contact the document service." }, { status: 502 });
  }
}
