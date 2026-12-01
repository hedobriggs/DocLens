
import { NextRequest, NextResponse } from "next/server";
import {
  createSession,
  sessionCookieOptions,
  SESSION_COOKIE,
  userIdForEmail,
  verifyCredentials,
} from "../../../../lib/auth";
import { clientAddress, LoginLimiter } from "../../../../lib/rate-limit";
import { backendUrl } from "../../../../lib/backend";

export const runtime = "nodejs";

const limiter = new LoginLimiter();

export async function POST(request: NextRequest) {
  try {
    const body = await request.json();

    if (
      typeof body.email !== "string" ||
      typeof body.password !== "string"
    ) {
      return NextResponse.json(
        { error: "Email and password are required." },
        { status: 400 }
      );
    }

    const address = clientAddress(request.headers);
    const wait = limiter.retryAfter(address, body.email);
    if (wait > 0) {
      return NextResponse.json(
        { error: "Too many sign-in attempts. Please wait and try again." },
        { status: 429, headers: { "Retry-After": String(wait) } }
      );
    }

    const valid = await verifyCredentials(
      body.email,
      body.password
    );
    if (valid) limiter.succeeded(address, body.email);
    else limiter.failed(address, body.email);
    try {
  await fetch(backendUrl("/internal/auth-event"), {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-DocLens-Internal-Key": process.env.DOCLENS_SESSION_SECRET || "",
    },
    body: JSON.stringify({
      outcome: valid ? "success" : "failure",
    }),
    signal: AbortSignal.timeout(2000),
  });
} catch (error) {
  console.error("Authentication metrics unavailable:", error);
}

    if (!valid) {
      return NextResponse.json(
        { error: "Invalid email or password." },
        { status: 401 }
      );
    }

    const token = await createSession(userIdForEmail(body.email), body.email.trim().toLowerCase());

    const response = NextResponse.json({
      success: true,
    });

    response.cookies.set(
      SESSION_COOKIE,
      token,
      sessionCookieOptions
    );

    return response;
  } catch (error) {
    console.error("Login failed:", error);

    return NextResponse.json(
      { error: "Unable to sign in." },
      { status: 500 }
    );
  }
}

