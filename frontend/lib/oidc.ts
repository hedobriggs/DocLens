import "server-only";

import { createHash, randomBytes } from "node:crypto";
import { createRemoteJWKSet, jwtVerify, SignJWT } from "jose";

// Sign-in through Authentik (or any OpenID Connect provider). Authentik shows
// the Google, LinkedIn and email options and handles sign-up; DocLens only
// receives a verified user ID and email back.
//
// Settings (all required to turn it on):
//   OIDC_ISSUER         e.g. https://auth.example.com/application/o/doclens/
//   OIDC_CLIENT_ID      from the Authentik provider
//   OIDC_CLIENT_SECRET  from the Authentik provider
//   DOCLENS_PUBLIC_URL  e.g. https://doclens.example.com (for the callback URL)

export const FLOW_COOKIE = "doclens_sso";
const FLOW_SECONDS = 600;
const SUB = /^[A-Za-z0-9._:@-]{1,120}$/;

type Discovery = {
  issuer: string;
  authorization_endpoint: string;
  token_endpoint: string;
  jwks_uri: string;
};

function settings() {
  const issuer = process.env.OIDC_ISSUER?.trim();
  const clientId = process.env.OIDC_CLIENT_ID?.trim();
  const clientSecret = process.env.OIDC_CLIENT_SECRET?.trim();
  const publicUrl = process.env.DOCLENS_PUBLIC_URL?.trim().replace(/\/+$/, "");
  if (!issuer || !clientId || !clientSecret || !publicUrl) return null;
  return { issuer, clientId, clientSecret, redirectUri: `${publicUrl}/api/auth/callback` };
}

export function ssoEnabled(): boolean {
  return settings() !== null;
}

let discovery: { issuer: string; value: Promise<Discovery> } | null = null;
let jwks: { uri: string; keys: ReturnType<typeof createRemoteJWKSet> } | null = null;

async function discover(issuer: string): Promise<Discovery> {
  if (!discovery || discovery.issuer !== issuer) {
    const url = issuer.replace(/\/?$/, "/") + ".well-known/openid-configuration";
    const value = fetch(url, { cache: "no-store", signal: AbortSignal.timeout(5000) }).then(async (response) => {
      if (!response.ok) throw new Error(`OpenID discovery failed (${response.status})`);
      return (await response.json()) as Discovery;
    });
    discovery = { issuer, value };
    value.catch(() => { discovery = null; }); // retry on the next sign-in
  }
  return discovery.value;
}

function keys(uri: string) {
  if (!jwks || jwks.uri !== uri) jwks = { uri, keys: createRemoteJWKSet(new URL(uri)) };
  return jwks.keys;
}

const base64url = (data: Buffer) => data.toString("base64url");
const random = () => base64url(randomBytes(32));

function flowKey(): Uint8Array {
  const secret = process.env.DOCLENS_SESSION_SECRET;
  if (!secret || secret.length < 32) throw new Error("DOCLENS_SESSION_SECRET is not configured.");
  return new TextEncoder().encode(secret);
}

// Step 1: where to send the browser, plus a short-lived signed cookie that
// remembers this attempt (state, nonce and PKCE verifier).
export async function startSignIn(): Promise<{ url: string; cookie: string }> {
  const config = settings();
  if (!config) throw new Error("Sign-in service is not configured.");
  const provider = await discover(config.issuer);
  const state = random(), nonce = random(), verifier = random();
  const url = new URL(provider.authorization_endpoint);
  url.search = new URLSearchParams({
    response_type: "code",
    client_id: config.clientId,
    redirect_uri: config.redirectUri,
    scope: "openid email profile",
    state,
    nonce,
    code_challenge: base64url(createHash("sha256").update(verifier).digest()),
    code_challenge_method: "S256",
  }).toString();
  const cookie = await new SignJWT({ state, nonce, verifier })
    .setProtectedHeader({ alg: "HS256" })
    .setAudience("doclens-sso")
    .setIssuedAt()
    .setExpirationTime(`${FLOW_SECONDS}s`)
    .sign(flowKey());
  return { url: url.toString(), cookie };
}

export class SignInError extends Error {
  constructor(public code: "sso" | "sso-email", message: string) {
    super(message);
  }
}

// Step 2: check the provider's answer and return the DocLens user.
export async function finishSignIn(
  params: URLSearchParams,
  flowCookie: string | undefined
): Promise<{ id: string; email: string }> {
  const config = settings();
  if (!config) throw new SignInError("sso", "Sign-in service is not configured.");
  if (!flowCookie) throw new SignInError("sso", "Sign-in attempt expired.");
  let flow: Record<string, unknown>;
  try {
    flow = (await jwtVerify(flowCookie, flowKey(), { audience: "doclens-sso", algorithms: ["HS256"] })).payload;
  } catch {
    throw new SignInError("sso", "Sign-in attempt expired.");
  }
  const code = params.get("code");
  if (params.get("error") || !code || typeof flow.state !== "string" || params.get("state") !== flow.state) {
    throw new SignInError("sso", "Sign-in was cancelled or did not match.");
  }

  const provider = await discover(config.issuer);
  const response = await fetch(provider.token_endpoint, {
    method: "POST",
    headers: {
      "Content-Type": "application/x-www-form-urlencoded",
      Authorization: "Basic " + Buffer.from(
        `${encodeURIComponent(config.clientId)}:${encodeURIComponent(config.clientSecret)}`
      ).toString("base64"),
    },
    body: new URLSearchParams({
      grant_type: "authorization_code",
      code,
      redirect_uri: config.redirectUri,
      code_verifier: String(flow.verifier),
    }),
    cache: "no-store",
    signal: AbortSignal.timeout(10000),
  });
  if (!response.ok) throw new SignInError("sso", `Token exchange failed (${response.status})`);
  const tokens = (await response.json()) as { id_token?: string };
  if (!tokens.id_token) throw new SignInError("sso", "No ID token returned.");

  const { payload } = await jwtVerify(tokens.id_token, keys(provider.jwks_uri), {
    issuer: provider.issuer,
    audience: config.clientId,
  }).catch(() => {
    throw new SignInError("sso", "ID token could not be verified.");
  });
  if (payload.nonce !== flow.nonce) throw new SignInError("sso", "ID token nonce did not match.");
  if (typeof payload.sub !== "string" || !SUB.test(payload.sub)) {
    throw new SignInError("sso", "ID token has an unusable subject.");
  }
  const email = typeof payload.email === "string" ? payload.email.trim().toLowerCase() : "";
  if (payload.email_verified !== true || !/^[\x21-\x7e]+@[\x21-\x7e]+$/.test(email) || email.length > 320) {
    throw new SignInError("sso-email", "A verified email address is required.");
  }
  return { id: `oidc:${payload.sub}`, email };
}
