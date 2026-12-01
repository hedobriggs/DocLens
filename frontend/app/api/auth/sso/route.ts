import { NextResponse } from "next/server";
import { FLOW_COOKIE, startSignIn } from "../../../../lib/oidc";
import { sessionCookieOptions } from "../../../../lib/auth";

export const runtime = "nodejs";

// Sends the browser to the sign-in service (Google, LinkedIn or email).
export async function GET() {
  const home = process.env.DOCLENS_PUBLIC_URL?.trim().replace(/\/+$/, "") || "";
  try {
    const { url, cookie } = await startSignIn();
    const response = NextResponse.redirect(url, 303);
    response.cookies.set(FLOW_COOKIE, cookie, { ...sessionCookieOptions, maxAge: 600 });
    return response;
  } catch (error) {
    console.error("Sign-in could not start:", error);
    return NextResponse.redirect(`${home}/?error=sso`, 303);
  }
}
