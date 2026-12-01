import { NextResponse } from "next/server";
import { cookies } from "next/headers";
import {
  SESSION_COOKIE,
  USER_HEADER,
  sessionCookieOptions,
  sessionUser,
} from "../../../lib/auth";
import { deleteSignInAccount } from "../../../lib/authentik";
import { backendUrl } from "../../../lib/backend";

export const runtime = "nodejs";

// Delete everything belonging to the signed-in user, then sign them out.
// (Signing out on its own keeps all data.)
export async function DELETE() {
  const user = await sessionUser((await cookies()).get(SESSION_COOKIE)?.value);
  const userId = user?.id;
  if (!userId) {
    return NextResponse.json({ detail: "Please sign in again." }, { status: 401 });
  }
  const secret = process.env.DOCLENS_SESSION_SECRET;
  if (!secret) {
    return NextResponse.json({ detail: "Server authentication is not configured." }, { status: 503 });
  }
  try {
    const response = await fetch(backendUrl("/account"), {
      method: "DELETE",
      headers: { "X-DocLens-Internal-Key": secret, [USER_HEADER]: userId },
      cache: "no-store",
      signal: AbortSignal.timeout(120000),
    });
    if (response.status !== 204) {
      return NextResponse.json(await response.json(), { status: response.status });
    }
    // Accounts from the sign-in service (Google, LinkedIn, email) are removed there too.
    if (userId.startsWith("oidc:") && user.email) await deleteSignInAccount(user.email);
    const signedOut = new NextResponse(null, { status: 204 });
    signedOut.cookies.set(SESSION_COOKIE, "", { ...sessionCookieOptions, maxAge: 0 });
    return signedOut;
  } catch {
    return NextResponse.json({ detail: "Unable to contact the document service." }, { status: 502 });
  }
}
