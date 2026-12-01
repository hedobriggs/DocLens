# Sign-in with Google, LinkedIn or email (Authentik)

DocLens does not store passwords for its users. People sign in through
**Authentik**, which shows the Google, LinkedIn and email options, handles
sign-up and email verification, and sends DocLens back a verified user ID and
email address (OpenID Connect). Each user's documents are tied to that ID.

The built-in administrator email and password from `.env` keep working as a
fallback, with a login rate limit.

## How it fits together

```
Browser ──> Traefik ──> DocLens  ── "Sign in or create an account" ──┐
                │                                                  │
                └────> Authentik  <────────────────────────────────┘
                         ├─ Google
                         ├─ LinkedIn
                         └─ Email + password (with email verification)
```

1. The person clicks **Sign in or create an account** on DocLens.
2. DocLens sends them to Authentik (`/api/auth/sso`).
3. They pick Google, LinkedIn or email in Authentik.
4. Authentik sends them back to `/api/auth/callback` with a one-time code.
5. DocLens checks the code (PKCE, state, nonce, signed ID token) and signs them in.
   The DocLens user ID is `oidc:<Authentik subject>`.

## One-time setup in Authentik

Replace `auth.example.com` and `doclens.example.com` with your own addresses.

### 1. Create the DocLens provider and application

In the Authentik admin interface:

1. **Applications → Providers → Create → OAuth2/OpenID Provider**
   - Name: `DocLens`
   - Authorization flow: `default-provider-authorization-implicit-consent`
   - Client type: **Confidential**
   - Redirect URI (strict): `https://doclens.example.com/api/auth/callback`
   - Signing key: the default `authentik Self-signed Certificate`
   - Subject mode: **Based on the User's UUID** (stable, not the email)
   - Scopes: keep `openid`, `email`, `profile`
2. **Applications → Applications → Create**
   - Name: `DocLens`, Slug: `doclens`, Provider: `DocLens`
3. Copy the **Client ID** and **Client Secret** from the provider.

### 2. Add Google

1. In Google Cloud Console → APIs & Services → Credentials, create an
   **OAuth client ID** (Web application) with the redirect URI
   `https://auth.example.com/source/oauth/callback/google/`.
2. In Authentik: **Directory → Federation and Social login → Create → Google OAuth Source**.
   Slug `google`, paste the Google client ID and secret.

### 3. Add LinkedIn

1. In the LinkedIn developer portal, create an app and add the product
   **Sign In with LinkedIn using OpenID Connect**. Redirect URL:
   `https://auth.example.com/source/oauth/callback/linkedin/`.
2. In Authentik: **Create → OpenID OAuth Source**. Slug `linkedin`, paste the
   client ID and secret, and set the OIDC well-known URL to
   `https://www.linkedin.com/oauth/.well-known/openid-configuration`.

### 4. Allow email sign-up

1. Configure Authentik's email settings (SMTP) so it can send verification emails.
2. Use an **enrollment flow** that asks for email and password and includes an
   **email verification stage**. DocLens refuses accounts whose email is not
   verified (`email_verified` must be true).
3. On the default **authentication flow**, add the Google and LinkedIn sources
   and the enrollment flow, so the sign-in page shows all three options.
4. Add a **reputation policy** to the authentication flow so repeated wrong
   passwords are slowed down in Authentik too.

### 5. Let account deletion remove the Authentik account (recommended)

When someone deletes their DocLens account, DocLens can delete their Authentik
user too, so no login or email is kept.

1. **Directory → Users → Create service account** named `doclens-cleanup`.
2. Give it permission to view and delete users (Directory → Roles).
3. **Directory → Tokens and App passwords → Create**, intent **API Token**, user
   `doclens-cleanup`.

Without this, DocLens data is still deleted, but the Authentik account stays.

## Settings in DocLens `.env`

```sh
DOCLENS_PUBLIC_URL=https://doclens.example.com
OIDC_ISSUER=https://auth.example.com/application/o/doclens/
OIDC_CLIENT_ID=<from step 1>
OIDC_CLIENT_SECRET=<from step 1>
AUTHENTIK_URL=https://auth.example.com          # optional, step 5
AUTHENTIK_API_TOKEN=<from step 5>               # optional, step 5
```

Then `docker compose up -d`. The login page shows **Sign in or create an
account** once all of `DOCLENS_PUBLIC_URL`, `OIDC_ISSUER`, `OIDC_CLIENT_ID` and
`OIDC_CLIENT_SECRET` are set.

## Login rate limits (three layers)

| Where | What it does |
| --- | --- |
| DocLens administrator login | 5 wrong passwords per address and email, or 20 per address, in 15 minutes, then `429 Too Many Requests` until the window passes |
| Authentik | Reputation policy slows down repeated failures for Google/LinkedIn/email accounts |
| Traefik | Caps request bursts to the sign-in routes before they reach the apps |

Traefik labels for the DocLens frontend (home server):

```yaml
labels:
  - traefik.http.middlewares.doclens-login-limit.ratelimit.average=10
  - traefik.http.middlewares.doclens-login-limit.ratelimit.period=1m
  - traefik.http.middlewares.doclens-login-limit.ratelimit.burst=5
  - traefik.http.routers.doclens-login.rule=Host(`doclens.example.com`) && PathPrefix(`/api/auth`)
  - traefik.http.routers.doclens-login.middlewares=doclens-login-limit
```

The DocLens limit uses the last `X-Forwarded-For` address, which Traefik sets to
the real client. Only expose DocLens through Traefik so this address is trusted.

## Existing data

Users who signed in with the administrator password have IDs `local:…`; users
from Authentik have `oidc:…`. They are separate accounts even with the same email.
