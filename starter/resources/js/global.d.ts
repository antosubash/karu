// Karu flashes validation errors as Record<string, string[]> (every message per field), not
// Inertia's default first-message strings; tell @inertiajs/core so `form.errors.email` is a
// string[]. Add your shared props here too, e.g. `sharedPageProps: { auth: { user: User | null } }`.
import "@inertiajs/core";

declare module "@inertiajs/core" {
  export interface InertiaConfig {
    errorValueType: string[];
  }
}
