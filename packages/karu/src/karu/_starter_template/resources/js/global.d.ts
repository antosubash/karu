// What Karu sends, for @inertiajs/core. Validation errors are Record<string, string[]> (every
// message per field), not Inertia's default first-message strings, so `form.errors.email` is a
// string[]. `flash` holds what the app passes to inertia.flash(); Karu itself sets `error`.
// Add your shared props here too, e.g. `sharedPageProps: { auth: { user: User | null } }`.
import "@inertiajs/core";

declare module "@inertiajs/core" {
  export interface InertiaConfig {
    errorValueType: string[];
    flashDataType: { error?: string; status?: string };
  }
}
