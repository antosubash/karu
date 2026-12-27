import { usePage } from "@inertiajs/react";

type Brand = {
  name: string;
  logo?: string | null;
  logo_dark?: string | null;
  /** "light" or "dark" when the page has one look, else "": the device decides. */
  mode?: string;
};

/** The brand's logo, or the first letter of its name and the name. */
export function BrandLogo() {
  const { brand } = usePage<{ brand: Brand }>().props;

  if (!brand.logo) {
    return (
      <>
        <span
          aria-hidden="true"
          className="grid size-7 shrink-0 place-items-center rounded-md bg-accent text-on-accent"
        >
          {Array.from(brand.name)[0]?.toUpperCase()}
        </span>
        {brand.name}
      </>
    );
  }
  return (
    <picture>
      {brand.logo_dark && brand.mode !== "light" ? (
        <source
          srcSet={brand.logo_dark.replaceAll(" ", "%20")}
          media={brand.mode ? undefined : "(prefers-color-scheme: dark)"}
        />
      ) : null}
      <img src={brand.logo} alt={brand.name} className="block h-7 w-auto" />
    </picture>
  );
}
