
import "server-only";

import { createHash } from "node:crypto";
import { compare } from "bcryptjs";
import { SignJWT, jwtVerify } from "jose";

export const SESSION_COOKIE = "doclens_session";

const SESSION_DURATION = 60 * 60 * 8; // 8 hours

function getSessionKey(): Uint8Array {
  const secret = process.env.DOCLENS_SESSION_SECRET;

  if (!secret || secret.length < 32) {
    throw new Error("DOCLENS_SESSION_SECRET is not configured.");
  }

  return new TextEncoder().encode(secret);
}

export async function verifyCredentials(
  email: string,
  password: string
): Promise<boolean> {
  const configuredEmail = process.env.DOCLENS_ADMIN_EMAIL;
  const passwordHash = process.env.DOCLENS_ADMIN_PASSWORD_HASH;

  if (!configuredEmail || !passwordHash) {
    throw new Error("DocLens admin credentials are not configured.");
  }

  const emailMatches =
    email.trim().toLowerCase() === configuredEmail.toLowerCase();

  const passwordMatches = await compare(password, passwordHash);

  return emailMatches && passwordMatches;
}

// Header the backend uses to scope every document, vector and query to one user.
export const USER_HEADER = "X-DocLens-User";

// Stable, opaque user ID for the built-in email/password account. It never
// contains the email itself. A future sign-in provider supplies its own ID.
export function userIdForEmail(email: string): string {
  const digest = createHash("sha256")
    .update(email.trim().toLowerCase())
    .digest("hex")
    .slice(0, 32);
  return `local:${digest}`;
}

const USER_ID = /^[A-Za-z0-9._:@-]{1,128}$/;

// Contact email for data notices (e.g. the auto-delete warning), sent to the backend.
export const USER_EMAIL_HEADER = "X-DocLens-User-Email";

export async function createSession(userId: string, email?: string): Promise<string> {
  if (!USER_ID.test(userId)) {
    throw new Error("Invalid user ID.");
  }

  return new SignJWT({ role: "admin", ...(email ? { email } : {}) })
    .setSubject(userId)
    .setProtectedHeader({ alg: "HS256" })
    .setIssuer("doclens")
    .setAudience("doclens-frontend")
    .setIssuedAt()
    .setExpirationTime(`${SESSION_DURATION}s`)
    .sign(getSessionKey());
}

// The signed-in user's ID and email (when known), or null.
export async function sessionUser(
  token: string | undefined
): Promise<{ id: string; email: string | null } | null> {
  if (!token) return null;
  try {
    const { payload } = await jwtVerify(token, getSessionKey(), {
      issuer: "doclens",
      audience: "doclens-frontend",
      algorithms: ["HS256"],
    });
    const id = payload.sub;
    if (payload.role !== "admin" || typeof id !== "string" || !USER_ID.test(id)) return null;
    const email = typeof payload.email === "string" && /^[^\s@]+@[^\s@]+$/.test(payload.email) &&
      /^[\x21-\x7e]+$/.test(payload.email) ? payload.email : null; // headers must be plain ASCII
    return { id, email };
  } catch {
    return null;
  }
}

// Returns the signed-in user's ID, or null when the session is missing or invalid.
// Sessions created before per-user data (no subject) must sign in again.
export async function verifySession(
  token: string | undefined
): Promise<string | null> {
  if (!token) return null;

  try {
    const { payload } = await jwtVerify(token, getSessionKey(), {
      issuer: "doclens",
      audience: "doclens-frontend",
      algorithms: ["HS256"],
    });

    if (payload.role !== "admin") return null;
    const userId = payload.sub;
    return typeof userId === "string" && USER_ID.test(userId) ? userId : null;
  } catch {
    return null;
  }
}

export const sessionCookieOptions = {
  httpOnly: true,
  secure: process.env.NODE_ENV === "production",
  sameSite: "lax" as const,
  path: "/",
  maxAge: SESSION_DURATION,
};

