import "server-only";

// Address of the DocLens API as seen from the frontend container.
//
// Plain HTTP is deliberate: the backend is only reachable on the private Docker
// network between the two containers (it publishes no port), and every request
// carries the internal key. Browsers never talk to it; public traffic is HTTPS
// through Traefik. Set DOCLENS_BACKEND_URL only if the backend moves elsewhere.
const BACKEND_URL = (process.env.DOCLENS_BACKEND_URL || "http://backend:8000").replace(/\/+$/, "");

export function backendUrl(path: string): string {
  return `${BACKEND_URL}${path.startsWith("/") ? path : `/${path}`}`;
}
