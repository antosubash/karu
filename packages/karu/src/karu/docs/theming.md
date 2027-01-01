# Brand and Theme

A new Karu app looks finished before you design anything: calm grays, a blue-green accent, and light and dark mode. The colors pass WCAG level AA. This guide shows how to make the look your own and keep it easy to read and use. If you want a different look altogether, follow [Make Your Own Theme](custom-theme.md).

## Set Your Brand

Configure it once, in `app/bootstrap.py`. `brand=` takes a `Brand` or a `Callable[[Config], Brand]`:

```python
from karu import Brand, Options
from karu.brand import ColorPair, ThemeTokens

options = Options(
    brand=Brand(
        name="Northstar",
        logo="/static/logo-light.svg",
        logo_dark="/static/logo-dark.svg",
        favicon="/static/favicon.svg",
        tokens=ThemeTokens(
            accent=ColorPair("#0f766e", "#2dd4bf"),
            on_accent=ColorPair("#ffffff", "#042f2e"),
            radius="0.5rem",
        ),
    ),
)
```

What you leave out keeps its default. Most brands only need an accent, the text color on it, and a radius. The first color of a `ColorPair` is for light mode, the second for dark mode.

## Pick Colors by Their Job

A token is named after what it is for, not after how it looks. That is why one change reaches every page.

| Token | Use it for |
| --- | --- |
| `bg`, `surface`, `surface_subtle` | the page, cards on it, and quiet areas such as table headers |
| `ink`, `ink_muted` | text, and less important text |
| `border` | lines that only decorate, such as the edge of a card |
| `field_border` | the edge of inputs, which people must be able to see |
| `accent`, `on_accent` | links and the main button, and the text on that button |
| `accent_surface` | the selected item in a menu or list |
| `danger`, `on_danger`, `danger_surface` | errors and deleting, text on a red button, and the box behind an error |
| `success`, `success_surface`, `warning`, `warning_surface` | messages |

`field_border` and `accent_surface` follow your other colors unless you set them. The colors for hover and focus always do, and so does `--karu-accent-deep`.

## Welcome People

Two parts give an app a face. Both follow your brand, so there is nothing to design.

- **`--karu-accent-deep`** is a dark shade of your accent, for large areas such as the top of a login page. White text, `--karu-on-accent-deep`, is easy to read on it with any accent, in light and dark mode.
- **`--karu-kolam`** is a drawing of loops around dots, like the ones at the door of many Tamil homes. Karu chooses it from the name of your app. Use it as a mask, so that it takes any color:

```css
.kolam {
  aspect-ratio: 1;
  background: color-mix(in oklab, var(--karu-accent-deep) 40%, var(--karu-on-accent-deep));
  mask: var(--karu-kolam, linear-gradient(#0000, #0000)) center / contain no-repeat;
}
```

```html
<div class="kolam" aria-hidden="true"></div>
```

Keep it where people arrive, such as a welcome, login or home page, and don't put text on top of it. Two names can share a drawing, but most don't. The name is `Brand(name=...)`, or `config.app.name` without one.

## Do and Don't

**Colors**

- Do give `accent` a `ColorPair`. A color that is dark enough for white pages is too dark for black ones.
- Do set `on_accent` whenever you set `accent`. A light accent, such as yellow, needs dark text on it.
- Do keep `danger`, `success` and `warning` red, green and amber, and choose an accent that can't be mistaken for one of them.
- Do use one main button per screen. If everything has the accent color, nothing stands out.
- Don't write color values in templates and components. Use `var(--karu-accent)` or `bg-accent`, so that dark mode and the next change of the brand work by themselves.
- Don't show a state by color alone. Add words or an icon.
- Don't use pure black for dark mode. Make each layer a bit lighter than the one below it.

**Forms**

- Do give every field a visible `<label>`. A placeholder disappears as soon as someone types.
- Do show an error next to its field, say how to fix it, and keep what was typed.
- Do link the error to its field with `aria-invalid="true"` and `aria-describedby`, so that a screen reader reads it. In a template, give each field with an error `autofocus` too: the browser goes to the first one, which can be far down a long form on a phone.
- Do keep the text of fields at 16px or more on phones. Below that, iPhones zoom in.
- Don't use `border` for the edge of a field. Use `field_border`, which is darker.

**Layout and keyboard**

- Do make the main controls at least 44px high, and leave a margin at the edges of a phone.
- Do keep the focus outline. If you replace it, make the new one at least 2px wide with a contrast of 3:1.
- Do use `margin-inline-start` or `ms-4` instead of `margin-left` or `ml-4`, so that pages work in languages written from right to left.
- Don't load a web font only for a different look. The default `font_sans` uses the font of the device, which costs nothing to load.

## Check the Contrast

Text needs a contrast of 4.5:1, and field borders and focus outlines need 3:1. With `APP_DEBUG=true`, `serve` logs `brand.low_contrast` for each pair of hex colors that is too hard to read. Only colors written as `#rgb` or `#rrggbb` are checked, and the ones Karu calculates aren't. If you make `ink_muted` lighter than the default, look at the edge of your fields too, or set `field_border` yourself. Add a test so that a later change can't break it:

```python
from karu.brand import ColorPair, ThemeTokens, contrast_problems

tokens = ThemeTokens(
    accent=ColorPair("#0f766e", "#2dd4bf"),
    on_accent=ColorPair("#ffffff", "#042f2e"),
)


def test_the_brand_is_easy_to_read() -> None:
    assert contrast_problems(tokens) == []
```

## Example Brands

All of these pass the check. Copy one and change it.

Neutral, for tools where the content should stand out:

```python
from karu.brand import ColorPair, ThemeTokens

tokens = ThemeTokens(
    accent=ColorPair("#18181b", "#fafafa"),
    on_accent=ColorPair("#ffffff", "#18181b"),
    radius="0.375rem",
)
```

Warm, with its own backgrounds and text colors:

```python
from karu.brand import ColorPair, ThemeTokens

tokens = ThemeTokens(
    bg=ColorPair("#fbf7f2", "#17120e"),
    surface=ColorPair("#ffffff", "#211a15"),
    surface_subtle=ColorPair("#f4ece2", "#2c231c"),
    border=ColorPair("#e3d6c6", "#41342a"),
    ink=ColorPair("#2a1c12", "#f5ece3"),
    ink_muted=ColorPair("#6b5646", "#bda894"),
    accent=ColorPair("#9a3412", "#fdba74"),
    on_accent=ColorPair("#ffffff", "#2a1206"),
    radius="0.75rem",
)
```

Always dark. The light colors are still used in mails:

```python
from karu.brand import ColorPair, ThemeTokens

tokens = ThemeTokens(
    color_scheme="dark",
    accent=ColorPair("#6d28d9", "#c4b5fd"),
    on_accent=ColorPair("#ffffff", "#1e1038"),
)
```

## Change More Than the Tokens

- **`karu new` (React):** `resources/css/app.css` belongs to your app. Change its rules, or add classes to your components.
- **`karu new --jinja`:** the same goes for `public/css/app.css`.
- **Published pages (`karu-contrib[pages]`):** the styles of the blocks are in the CSS layer `karu-pages`, so a plain rule in your own style sheet wins over them.
- **Error pages:** in a React app, change `resources/js/pages/Error.tsx`. In other apps, add a view such as `errors/404.html`.
- **Mails:** pass `template=` to `make_password_reset_sender()` or `make_verification_sender()`.

## Reference

- **CSP-safe stylesheet (`/_karu/theme.css`):** Karu pre-renders your tokens once at startup into `--karu-*` CSS custom properties (`--karu-bg`, `--karu-surface`, `--karu-surface-subtle`, `--karu-border`, `--karu-ink`, `--karu-ink-muted`, `--karu-accent`, `--karu-on-accent`, `--karu-danger`, `--karu-on-danger`, `--karu-danger-surface`, `--karu-success`, `--karu-success-surface`, `--karu-warning`, `--karu-warning-surface`, `--karu-field-border`, `--karu-accent-surface`, `--karu-accent-hover`, `--karu-accent-deep`, `--karu-on-accent-deep`, `--karu-focus`, `--karu-radius`, `--karu-font-sans`, `--karu-font-mono`, `--karu-kolam`) using CSS `light-dark()`. Link it in templates with `<link rel="stylesheet" href="{{ theme_stylesheet() }}">` (content-hashed `?v=...` URL with immutable caching and `X-Content-Type-Options: nosniff`; zero inline `<style>` tags required).
- **Calculated colors:** `--karu-field-border` (the edge of inputs), `--karu-accent-surface` (a tint, such as for the selected menu item), `--karu-accent-hover` and `--karu-focus` follow your other tokens. Set `field_border` or `accent_surface` in `ThemeTokens` to choose those two yourself.
- **Kolam (`/_karu/kolam.svg`):** drawn once at startup and served like the stylesheet, with a content-hashed URL. A Content-Security-Policy needs `img-src 'self'` for it. `kolam_svg(name)` from `karu.brand` returns the drawing of any name.
- **One token contract across surfaces:**
  - `karu.view` exposes `brand`, `theme_stylesheet()`, and `theme_mode()` as template globals.
  - `karu.head` inherits `site_name`, favicon / `apple_touch_icon`, and light/dark `<meta name="theme-color">` via `app.head_config` (used by `head()` in templates and Inertia pages without a custom `head=`) when `Options(brand=...)` is set; per-page `Head` calls always win.
  - Tailwind v4 apps (`starter/` and `karu new`) bridge `--karu-*` via `@theme inline` in `resources/css/app.css` (`bg-bg`, `bg-surface`, `text-ink`, `text-ink-muted`, `border-border`, `border-field-border`, `bg-accent`, `hover:bg-accent-hover`, `text-on-accent`, `bg-accent-surface`, `text-danger`, `bg-danger-surface`, and the same for `success` and `warning`). The same file styles plain elements that have no `class`: `<main>`, `<h1>`, links, labels, fields and buttons, plus messages with `role="alert"` or `role="status"`. Headings, paragraphs, lists and file inputs are styled too. A `<button>` is the main action; give it `class="secondary"` or `class="danger"` for one that isn't. So a form looks right before you style it, and an element with a class of its own starts from Tailwind's reset, apart from the focus outline and the placeholder color. The file belongs to your app: change or remove these rules as you like.
  - `karu new --jinja`, `karu-contrib[admin]`, pages published with `karu-contrib[pages]`, and Karu's own error pages use the same `--karu-*` tokens. The password reset and verification mails use the light colors, if they are written as `#rgb` or `#rrggbb`.
- **Zero-FOUC light/dark toggle (`ThemePreference`):** Register `ThemePreference()` on `stacks.web` (after `EncryptCookies()`, or exclude `THEME_COOKIE_NAME` via `EncryptCookies(except_=(THEME_COOKIE_NAME,))` if client code reads the cookie) and set `theme_cookie("light" | "dark" | "system")` on a response. Templates emit `data-theme="{{ theme_mode() }}"` on `<html>` with no inline script and proper `Vary: Cookie` caching.
- **Validation:** URLs (`logo`, `logo_dark`, `favicon`, `apple_touch_icon`) are checked with `guard_url()`, and all CSS colors, radii, and font stacks are validated against a strict safe-value grammar at startup.
