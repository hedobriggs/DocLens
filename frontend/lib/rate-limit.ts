// Slows down password guessing on the built-in login.
//
// Each failed attempt is counted per (client address + email) and per client
// address. After too many failures inside the window, that key is locked until
// the window passes. A successful sign-in clears its (address + email) count.
// Kept in memory: one frontend process, and a restart only resets the counts.
// Traefik and Authentik add their own limits in front of this.

export type Limits = { perAccount: number; perAddress: number; windowMs: number };

export const DEFAULT_LIMITS: Limits = { perAccount: 5, perAddress: 20, windowMs: 15 * 60 * 1000 };
const MAX_KEYS = 10000;

export class LoginLimiter {
  private failures = new Map<string, number[]>();
  private limits: Limits;
  private now: () => number;

  constructor(limits: Limits = DEFAULT_LIMITS, now: () => number = Date.now) {
    this.limits = limits;
    this.now = now;
  }

  private recent(key: string): number[] {
    const since = this.now() - this.limits.windowMs;
    const times = (this.failures.get(key) || []).filter((time) => time > since);
    if (times.length) this.failures.set(key, times);
    else this.failures.delete(key);
    return times;
  }

  private keys(address: string, email: string) {
    return [
      { key: `a:${address}|${email.trim().toLowerCase()}`, limit: this.limits.perAccount },
      { key: `i:${address}`, limit: this.limits.perAddress },
    ];
  }

  // Seconds to wait before trying again, or 0 when an attempt is allowed.
  retryAfter(address: string, email: string): number {
    let wait = 0;
    for (const { key, limit } of this.keys(address, email)) {
      const times = this.recent(key);
      if (times.length >= limit) {
        const unlock = times[times.length - limit] + this.limits.windowMs;
        wait = Math.max(wait, Math.ceil((unlock - this.now()) / 1000));
      }
    }
    return wait;
  }

  failed(address: string, email: string): void {
    if (this.failures.size > MAX_KEYS) this.prune();
    for (const { key } of this.keys(address, email)) {
      this.failures.set(key, [...this.recent(key), this.now()]);
    }
  }

  succeeded(address: string, email: string): void {
    this.failures.delete(this.keys(address, email)[0].key);
  }

  private prune(): void {
    for (const key of [...this.failures.keys()]) this.recent(key);
    // Still too many: drop the oldest entries rather than grow without bound.
    for (const key of this.failures.keys()) {
      if (this.failures.size <= MAX_KEYS) break;
      this.failures.delete(key);
    }
  }
}

// The client address as seen by the proxy in front of DocLens. Traefik appends
// the real peer address as the last X-Forwarded-For entry, so earlier entries
// (which a client can set) are ignored.
export function clientAddress(headers: Headers): string {
  const forwarded = headers.get("x-forwarded-for");
  const last = forwarded?.split(",").map((part) => part.trim()).filter(Boolean).pop();
  return (last || headers.get("x-real-ip") || "unknown").slice(0, 64);
}
