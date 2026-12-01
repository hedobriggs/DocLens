// Sign-in checks: the login rate limit and the Authentik (OpenID Connect) flow.
//
// Runs the built frontend (`npm --prefix frontend run build` first) against a
// fake sign-in provider on 127.0.0.1. Synthetic users only; no network.
//   node --test tests/test_login_security.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const crypto = require('node:crypto');
const path = require('node:path');
const { spawn } = require('node:child_process');

const FRONTEND = path.resolve(__dirname, '../frontend');
const fromFrontend = (name) => require(require.resolve(name, { paths: [FRONTEND] }));
const SECRET = crypto.randomBytes(32).toString('hex');
const ADMIN = { email: 'admin@synthetic.invalid', password: 'Synthetic-Password-2026' };
const CLIENT = { id: 'doclens-test', secret: 'synthetic-client-secret' };

function listen(server) {
  return new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve(server.address().port)));
}

async function freePort() {
  const server = http.createServer();
  const port = await listen(server);
  await new Promise((resolve) => server.close(resolve));
  return port;
}

// A tiny OpenID Connect provider standing in for Authentik.
async function fakeProvider(jose) {
  const { publicKey, privateKey } = await jose.generateKeyPair('RS256');
  const jwk = { ...(await jose.exportJWK(publicKey)), kid: 'k1', alg: 'RS256', use: 'sig' };
  const codes = new Map();
  const state = { user: { sub: 'synthetic-user-1', email: 'Person@Synthetic.invalid', email_verified: true } };
  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, issuer);
    const json = (status, body) => { res.writeHead(status, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(body)); };
    if (url.pathname === '/o/doclens/.well-known/openid-configuration') {
      return json(200, { issuer, authorization_endpoint: issuer + 'authorize', token_endpoint: issuer + 'token', jwks_uri: issuer + 'jwks' });
    }
    if (url.pathname === '/o/doclens/jwks') return json(200, { keys: [jwk] });
    if (url.pathname === '/o/doclens/token' && req.method === 'POST') {
      let body = '';
      for await (const chunk of req) body += chunk;
      const form = new URLSearchParams(body);
      const expected = 'Basic ' + Buffer.from(`${CLIENT.id}:${CLIENT.secret}`).toString('base64');
      const issued = codes.get(form.get('code'));
      codes.delete(form.get('code'));
      const challenge = crypto.createHash('sha256').update(form.get('code_verifier') || '').digest('base64url');
      if (req.headers.authorization !== expected || !issued || challenge !== issued.challenge ||
          form.get('redirect_uri') !== issued.redirect) return json(400, { error: 'invalid_grant' });
      const idToken = await new jose.SignJWT({ ...state.user, nonce: issued.nonce })
        .setProtectedHeader({ alg: 'RS256', kid: 'k1' })
        .setIssuer(issuer).setAudience(CLIENT.id).setIssuedAt().setExpirationTime('5m')
        .sign(privateKey);
      return json(200, { access_token: 'synthetic', token_type: 'Bearer', id_token: idToken });
    }
    json(404, {});
  });
  const port = await listen(server);
  const issuer = `http://127.0.0.1:${port}/o/doclens/`;
  // What the provider does after the person signs in: hand out a one-time code.
  state.authorize = (location) => {
    const params = new URL(location).searchParams;
    const code = crypto.randomBytes(8).toString('hex');
    codes.set(code, { challenge: params.get('code_challenge'), nonce: params.get('nonce'), redirect: params.get('redirect_uri') });
    return { code, state: params.get('state'), params };
  };
  return { server, issuer, state };
}

let app, provider, base, jose;

test.before(async () => {
  jose = await import(require.resolve('jose', { paths: [FRONTEND] }));
  const bcrypt = fromFrontend('bcryptjs');
  provider = await fakeProvider(jose);
  const port = await freePort();
  base = `http://127.0.0.1:${port}`;
  app = spawn(path.join(FRONTEND, 'node_modules/.bin/next'), ['start', '-p', String(port), '-H', '127.0.0.1'], {
    cwd: FRONTEND,
    env: {
      PATH: process.env.PATH, NODE_ENV: 'production', NO_PROXY: '127.0.0.1,localhost',
      DOCLENS_SESSION_SECRET: SECRET, DOCLENS_ADMIN_EMAIL: ADMIN.email,
      DOCLENS_ADMIN_PASSWORD_HASH: bcrypt.hashSync(ADMIN.password, 4),
      OIDC_ISSUER: provider.issuer, OIDC_CLIENT_ID: CLIENT.id, OIDC_CLIENT_SECRET: CLIENT.secret,
      DOCLENS_PUBLIC_URL: base,
    },
    stdio: ['ignore', 'ignore', 'inherit'],
  });
  for (let i = 0; i < 120; i++) {
    try { if ((await fetch(base + '/privacy')).ok) return; } catch {}
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  throw new Error('frontend did not start; run the frontend build first');
});

test.after(() => { app?.kill(); provider?.server.close(); });

const cookieValue = (response, name) =>
  response.headers.getSetCookie().map((c) => c.split(';')[0]).find((c) => c.startsWith(name + '='))?.slice(name.length + 1);

async function signIn({ tamperState = false } = {}) {
  const start = await fetch(base + '/api/auth/sso', { redirect: 'manual' });
  assert.equal(start.status, 303);
  const flow = cookieValue(start, 'doclens_sso');
  assert.ok(flow, 'sign-in attempt cookie is set');
  const location = start.headers.get('location');
  const { code, state, params } = provider.state.authorize(location);
  assert.ok(location.startsWith(provider.issuer + 'authorize'));
  assert.equal(params.get('code_challenge_method'), 'S256');
  assert.equal(params.get('redirect_uri'), base + '/api/auth/callback');
  const back = new URLSearchParams({ code, state: tamperState ? 'other' : state });
  return fetch(`${base}/api/auth/callback?${back}`, { redirect: 'manual', headers: { Cookie: `doclens_sso=${flow}` } });
}

test('login page offers Google, LinkedIn or email sign-in when configured', async () => {
  const html = await (await fetch(base + '/')).text();
  assert.match(html, /Sign in or create an account/);
  assert.match(html, /href="\/api\/auth\/sso"/);
});

test('sign-in through the provider creates a DocLens session for that user', async () => {
  const response = await signIn();
  assert.equal(response.status, 303);
  assert.equal(response.headers.get('location'), base + '/dashboard');
  const session = cookieValue(response, 'doclens_session');
  const { payload } = await jose.jwtVerify(session, new TextEncoder().encode(SECRET), { issuer: 'doclens', audience: 'doclens-frontend' });
  assert.equal(payload.sub, 'oidc:synthetic-user-1');
  assert.equal(payload.email, 'person@synthetic.invalid');
});

test('a mismatched state is refused', async () => {
  const response = await signIn({ tamperState: true });
  assert.equal(response.headers.get('location'), base + '/?error=sso');
  assert.equal(cookieValue(response, 'doclens_session'), undefined);
});

test('an unverified email is refused', async () => {
  provider.state.user = { ...provider.state.user, email_verified: false };
  try {
    const response = await signIn();
    assert.equal(response.headers.get('location'), base + '/?error=sso-email');
    assert.equal(cookieValue(response, 'doclens_session'), undefined);
  } finally {
    provider.state.user = { ...provider.state.user, email_verified: true };
  }
});

test('a callback without the attempt cookie is refused', async () => {
  const response = await fetch(base + '/api/auth/callback?code=x&state=y', { redirect: 'manual' });
  assert.equal(response.headers.get('location'), base + '/?error=sso');
});

test('password login is locked after five wrong attempts, per address', async () => {
  const login = (password, address) => fetch(base + '/api/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Forwarded-For': address },
    body: JSON.stringify({ email: ADMIN.email, password }),
  });
  for (let i = 0; i < 5; i++) assert.equal((await login('wrong-password', '198.51.100.7')).status, 401);
  const locked = await login(ADMIN.password, '198.51.100.7');
  assert.equal(locked.status, 429);
  assert.ok(Number(locked.headers.get('retry-after')) > 0);
  // A client cannot dodge the limit by adding its own X-Forwarded-For entry.
  assert.equal((await login(ADMIN.password, '203.0.113.9, 198.51.100.7')).status, 429);
  // Someone else is not locked out.
  assert.equal((await login(ADMIN.password, '192.0.2.44')).status, 200);
});

test('limiter counts per account and per address, and unlocks after the window', async () => {
  const { LoginLimiter } = await import(path.join(FRONTEND, 'lib/rate-limit.ts'));
  let now = 0;
  const limiter = new LoginLimiter({ perAccount: 2, perAddress: 3, windowMs: 1000 }, () => now);
  limiter.failed('a', 'x@y'); limiter.failed('a', 'x@y');
  assert.equal(limiter.retryAfter('a', 'x@y'), 1);
  assert.equal(limiter.retryAfter('a', 'other@y'), 0);
  limiter.failed('a', 'other@y');
  assert.equal(limiter.retryAfter('a', 'third@y'), 1, 'address limit applies across emails');
  now = 1001;
  assert.equal(limiter.retryAfter('a', 'x@y'), 0);
  limiter.failed('b', 'x@y'); limiter.succeeded('b', 'x@y');
  limiter.failed('b', 'x@y');
  assert.equal(limiter.retryAfter('b', 'x@y'), 0, 'success clears the account count');
});
