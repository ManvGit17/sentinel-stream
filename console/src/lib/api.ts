// Same-origin calls through the /api rewrite; the session is an httpOnly cookie.

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

function toLogin(): void {
  // A full load on purpose: nothing of the ended session stays in memory.
  if (window.location.pathname !== "/login") {
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination
    window.location.assign("/login");
  }
}

export async function api<T>(path: string, body?: unknown, method?: "GET" | "POST"): Promise<T> {
  const post = method === "POST" || body !== undefined;
  const response = await fetch(`/api${path}`, {
    method: post ? "POST" : "GET",
    // The gateway refuses a POST without this header (no other site can send it).
    headers: post ? { "X-Sentinel-Request": "1", "Content-Type": "application/json" } : {},
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
  });
  if (!response.ok) {
    if (response.status === 401 && path !== "/auth/login") toLogin();
    const detail = await response
      .json()
      .then((data: { detail?: unknown }) => data.detail)
      .catch(() => undefined);
    throw new ApiError(
      response.status,
      typeof detail === "string" ? detail : `request failed (${response.status})`,
    );
  }
  return response.status === 204 ? (undefined as T) : ((await response.json()) as T);
}
