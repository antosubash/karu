# Make Your Own Theme

You don't have to like how Karu looks. This guide takes you from a new accent to a look that has nothing left of the default. Go step by step, and stop when you like what you see: most apps need only the first step.

| Step | What changes | Where it shows |
| --- | --- | --- |
| [1. Tokens](#1-choose-your-tokens) | Colors, corners, fonts of the device, light or dark | Every page, also the admin panel, the other packages and error pages |
| [2. Panel](#2-change-the-panel-and-the-drawing) | The dark panel and the drawing on it | The pages of your app |
| [3. Layout](#3-change-the-layout) | Where things are | The pages that you change |

The tables of tokens, the do's and don'ts and the reference are in [Brand and Theme](theming.md).

## 1. Choose Your Tokens

Put the theme in `app/theme.py`. This one is soft and warm, with a plum accent and round corners:

```python
"""The look of the app."""

from karu.brand import ColorPair, ThemeTokens

THEME = ThemeTokens(
    # The page, cards on it, and quiet areas. Dark mode gets lighter with each layer.
    bg=ColorPair("#faf7fb", "#151017"),
    surface=ColorPair("#ffffff", "#1f1822"),
    surface_subtle=ColorPair("#f2ebf4", "#2a212e"),
    border=ColorPair("#e1d5e5", "#3f3344"),
    # Text, and less important text.
    ink=ColorPair("#23162a", "#f3ecf5"),
    ink_muted=ColorPair("#655470", "#b8a7c0"),
    # Links and the main button, and the text on that button.
    accent=ColorPair("#7a2e8a", "#dba6e8"),
    on_accent=ColorPair("#ffffff", "#2a0c32"),
    radius="1rem",
)
```

Turn it on in `app/bootstrap.py`:

```python
from karu import Brand
from karu.config import Config

from app.theme import THEME


def _brand(cfg: Config) -> Brand:
    return Brand(name=cfg.app.name, tokens=THEME)
```

Then add `brand=_brand` to `Options(...)` in the same file.

Choose in this order, because each color depends on the ones before it:

1. **`bg`, `surface` and `ink`** for both modes. They cover most of the screen, so they set the mood more than the accent does.
2. **`accent` and `on_accent`.** The accent has to be readable as a link on `bg` and on `surface`.
3. **`surface_subtle`, `border` and `ink_muted`**, between the first three.
4. **`danger`, `success` and `warning`** only if yours don't look right next to the new accent. Keep them red, green and amber.

Hover, focus, field borders and the dark panel follow by themselves. For one mode only, set `color_scheme="light"` or `"dark"`.

**Your own font.** `font_sans` takes any list of fonts. For one that devices don't have, put the file in `public/fonts/` and declare it in `public/css/app.css`. In a React app use `resources/fonts/` and `resources/css/app.css`, and write the address as `url("../fonts/nunito.woff2")`. People download it, so take one file in the format WOFF2, and keep a font of the device behind it: `font_sans="'Nunito', system-ui, sans-serif"`.

```css
@font-face {
  font-family: "Nunito";
  src: url("/static/fonts/nunito.woff2") format("woff2");
  font-weight: 200 900;
  font-display: swap;
}
```

The admin panel, the other packages and error pages don't load your style sheet, so they show the next font in the list.

## 2. Change the Panel and the Drawing

The welcome page, and with `--auth` the login and home pages, have a dark panel with a drawing. Three variables make it. Set them in your style sheet, which is `resources/css/app.css` in a React app and `public/css/app.css` with `--jinja`. Write them at the end of the file, outside of any `@layer`.

**Another color for the panel.** Take the colors from your tokens, so that they follow light and dark mode. This makes a quiet panel with normal text:

```css
:root {
  --karu-accent-deep: var(--karu-surface-subtle);
  --karu-on-accent-deep: var(--karu-ink);
}
```

To mix a color of your own, use `color-mix(in oklab, var(--karu-accent) 20%, var(--karu-surface))`, and check that the text has a contrast of 4.5:1. Don't use `light-dark()` in the style sheet of a React app: Vite rewrites it for old browsers in a way that needs `color-scheme` in the same file, and the color disappears.

The panel is made for a dark color, so it shows `logo_dark`, or without one, `logo` on a small box in the text color. On a light panel, change that: show `logo` in light mode too, in `components/BrandLogo.tsx` (`onDeep`), or in `layouts/base.html` (`deep`) with `--jinja`. Look at both modes afterwards.

**No drawing.** Don't write `none`: a mask that is `none` shows the whole box.

```css
:root {
  --karu-kolam: linear-gradient(#0000, #0000);
}
```

**Your own drawing.** Any picture with a transparent background works, because only its shape is used. With `--jinja` put it in `public/images/`. In a React app put it in `resources/images/`, and write `url("../images/pattern.svg")`:

```css
:root {
  --karu-kolam: url("/static/images/pattern.svg");
}
```

The admin panel and the other packages don't load your style sheet, so this step doesn't reach them.

## 3. Change the Layout

The files of a new app are yours. Nothing in Karu overwrites them. The login, navigation and home pages are there only if you made the app with `--auth`.

| To change | React, in `resources/js/` | `--jinja`, in `resources/views/` |
| --- | --- | --- |
| The welcome page | `pages/Welcome.tsx` | `pages/home.html` |
| The frame of login and sign-up | `components/AuthPage.tsx` | `layouts/auth.html`, and `public/css/login.css` |
| The navigation and frame for users | `components/AppShell.tsx` | `layouts/app.html`, and `public/css/shell.css` |
| The home page | `pages/Dashboard/Index.tsx` | `pages/dashboard/index.html` |
| Fields, buttons and headings | `resources/css/app.css` | `public/css/app.css` |
| The logo next to the name | `components/BrandLogo.tsx` | `layouts/base.html` |

Keep the names of the tokens. A page that takes its colors from them follows your theme, and the next one.

## Check It

1. Add the test, which fails when a pair of colors is too hard to read:

   ```python
   from karu.brand import contrast_problems

   from app.theme import THEME


   def test_the_theme_is_easy_to_read() -> None:
       assert contrast_problems(THEME) == []
   ```

   It checks the tokens, not what you set in a style sheet.

2. Open your pages on a phone and on a wide screen, in light and dark mode.
3. Run `uv run python main.py verify --browser`. It opens your pages in a browser and reports errors and pages that are wider than a phone.

## Use One Theme in Several Apps

A theme is plain Python, so share it the way you share other code: put `theme.py` in a small package, add that package to each app with `uv add`, and import `THEME` from it. The name and the logo stay in each app's `Brand`. Copy what you changed in step 2 into each style sheet.
