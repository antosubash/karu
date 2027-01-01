import { usePage } from "@inertiajs/react";

type Brand = {
  name: string;
  logo?: string | null;
  logo_dark?: string | null;
  /** "light" or "dark" when the page has one look, else "": the device decides. */
  mode?: string;
};

/** The brand's logo, or a small kolam and its name. `onDeep` is for the panel in `bg-accent-deep`. */
export function BrandLogo({ onDeep = false }: { onDeep?: boolean }) {
  const { brand } = usePage<{ brand: Brand }>().props;

  if (!brand.logo) {
    return (
      <>
        <svg
          aria-hidden="true"
          viewBox="-31 -31 62 62"
          className={`size-7.5 shrink-0 fill-none stroke-current stroke-[3.6] ${onDeep ? "" : "text-accent"}`}
        >
          <path d="M-10 0C-13 3 -16 6 -20 6C-23 6 -26 3 -26 0C-26 -3 -23 -6 -20 -6C-16 -6 -13 -3 -10 0C-8 2 -2 8 0 10C3 13 6 16 6 20C6 23 3 26 0 26C-3 26 -6 23 -6 20C-6 16 -3 13 0 10C2 8 8 2 10 0C13 -3 16 -6 20 -6C23 -6 26 -3 26 0C26 3 23 6 20 6C16 6 13 3 10 0C8 -2 2 -8 0 -10C-3 -13 -6 -16 -6 -20C-6 -23 -3 -26 0 -26C3 -26 6 -23 6 -20C6 -16 3 -13 0 -10C-2 -8 -8 -2 -10 0Z" />
        </svg>
        <span className="min-w-0 wrap-anywhere">{brand.name}</span>
      </>
    );
  }
  const dark = brand.logo_dark?.replaceAll(" ", "%20");
  if (onDeep) {
    // The logo for dark pages, or else the logo on white.
    return (
      <img
        src={dark ?? brand.logo}
        alt={brand.name}
        className={dark ? "block h-7 w-auto object-contain" : "block h-9 w-auto rounded-md object-contain bg-on-accent-deep p-1"}
      />
    );
  }
  return (
    <picture>
      {dark && brand.mode !== "light" ? (
        <source
          srcSet={dark}
          media={brand.mode ? undefined : "(prefers-color-scheme: dark)"}
        />
      ) : null}
      <img src={brand.logo} alt={brand.name} className="block h-7 w-auto object-contain" />
    </picture>
  );
}
