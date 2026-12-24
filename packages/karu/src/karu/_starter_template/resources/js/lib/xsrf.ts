/** The CSRF token Karu keeps in a cookie, for the `X-XSRF-TOKEN` header of a `fetch`. */
export function readXsrfToken(): string | null {
  const match = document.cookie.match(/(?:^|;\s*)XSRF-TOKEN=([^;]*)/);
  return match ? decodeURIComponent(match[1]) : null;
}
