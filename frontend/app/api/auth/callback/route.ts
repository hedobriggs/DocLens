import { NextRequest, NextResponse } from "next/server";
import { FLOW_COOKIE, finishSignIn, SignInError } from "../../../../lib/oidc";
import { createSession, SESSION_COOKIE, sessionCookieOptions } from "../../../../lib/auth";

export const runtime = "nodejs";

// The sign-in service sends the browser back here with a one-time code.
export async function GET(request: NextRequest) {
  const home = process.env.DOCLENS_PUBLIC_URL?.trim().replace(/\/+$/, "") || "";
  let target = `${home}/dashboard`;
  let session: string | null = null;
  try {
    const user = await finishSignIn(request.nextUrl.searchParams, request.cookies.get(FLOW_COOKIE)?.value);
    session = await createSession(user.id, user.email);
  } catch (error) {
    console.error("Sign-in failed:", error instanceof Error ? error.message : error);
    target = `${home}/?error=${error instanceof SignInError ? error.code : "sso"}`;
  }
  const response = NextResponse.redirect(target, 303);
  response.cookies.set(FLOW_COOKIE, "", { ...sessionCookieOptions, maxAge: 0 });
  if (session) response.cookies.set(SESSION_COOKIE, session, sessionCookieOptions);
  return response;
}
