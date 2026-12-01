import "server-only";

// Removes the person's sign-in account from Authentik when they delete their
// DocLens account, so their email and login are not kept either.
// Needs AUTHENTIK_URL (e.g. https://auth.example.com) and AUTHENTIK_API_TOKEN
// (an Authentik API token for a service account allowed to delete users).
// Without them, only DocLens data is deleted and the sign-in account stays.
export async function deleteSignInAccount(email: string): Promise<"deleted" | "skipped" | "failed"> {
  const base = process.env.AUTHENTIK_URL?.trim().replace(/\/+$/, "");
  const token = process.env.AUTHENTIK_API_TOKEN?.trim();
  if (!base || !token) return "skipped";
  const headers = { Authorization: `Bearer ${token}`, Accept: "application/json" };
  try {
    const search = await fetch(`${base}/api/v3/core/users/?${new URLSearchParams({ email })}`, {
      headers, cache: "no-store", signal: AbortSignal.timeout(10000),
    });
    if (!search.ok) throw new Error(`user lookup returned ${search.status}`);
    const { results } = (await search.json()) as { results?: { pk: number; email?: string }[] };
    // Only delete when exactly one account has this email.
    const matches = (results || []).filter((user) => user.email?.toLowerCase() === email.toLowerCase());
    if (matches.length !== 1) throw new Error(`expected one user, found ${matches.length}`);
    const removed = await fetch(`${base}/api/v3/core/users/${matches[0].pk}/`, {
      method: "DELETE", headers, cache: "no-store", signal: AbortSignal.timeout(10000),
    });
    if (removed.status !== 204 && removed.status !== 404) throw new Error(`delete returned ${removed.status}`);
    return "deleted";
  } catch (error) {
    console.error("Sign-in account was not deleted:", error instanceof Error ? error.message : error);
    return "failed";
  }
}
