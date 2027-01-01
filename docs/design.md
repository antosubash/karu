# Page Design

This is the foundation for every page that Karu ships: the pages of a new app, the companion packages, error pages and samples. Build new pages on it, and move an old page onto it when you work on that page.

The colors, fonts and do's and don'ts are in the guide [Brand and Theme](../packages/karu/src/karu/docs/theming.md), which app authors read too. This document adds the layout, the navigation and the parts.

![The login, home, admin overview and user list on a phone](images/design-phone.png)

![The user list on a tablet and the admin overview on a desktop](images/design-wide.png)

These pictures are the design, with sample data. They show where the pages are going, not how each page looks today. The [table below](#which-pages-follow-it) says which ones follow it.

## Principles

1. **The phone comes first.** Write the styles for a phone, then add to them with `min-width`. A page that only shrinks is not finished.
2. **The app's brand wins.** Every color comes from a `--karu-*` token, so that an app's accent and radius reach every page at once. Show its logo where it has one. Never write a color value in a page.
3. **One thing stands out.** One main button per screen. What needs attention comes before what is only good to know.
4. **No weight for looks.** Fonts of the device, no web fonts, no component package and no shared component stylesheet. Each page has its own small style sheet on the shared tokens.

## The Kolam

A kolam is the drawing of loops around dots that welcomes people at the door of many Tamil homes. Karu draws one for each app, chosen from the app's name, and serves it as an image that any page can use as a mask:

```css
.kolam {
  aspect-ratio: 1;
  background: color-mix(in oklab, var(--karu-accent-deep) 40%, var(--karu-on-accent-deep));
  mask: var(--karu-kolam, linear-gradient(#0000, #0000)) center / contain no-repeat;
}
```

The fallback hides the box where there is no kolam, such as on a page that doesn't load `/_karu/theme.css`. Without it, the box would be a solid square.

- Use it where people arrive: the welcome page, login and sign-up, and the greeting on a home page. Not behind tables, forms or other work.
- Put it on `--karu-accent-deep`, and never behind text.
- It is decoration. Draw it with an empty element that has `aria-hidden="true"`.

## Sizes of Screens

| | Phone, below 640px | Tablet, from 640px | Desktop, from 1024px |
| --- | --- | --- | --- |
| **Navigation** | Bar at the bottom with at most four items. The last one, "More", opens the rest | Rail of icons with labels | Sidebar with groups |
| **Login and sign-up** | The kolam on top, the form on a sheet below it | Two columns | Two columns |
| **Lists of records** | One row per record: name, one detail, state | Table | Table |
| **Forms** | One column, Save stays at the bottom of the screen | One column | Form and details side by side |
| **Page margin** | 16px | 28px | 40px |

Check each page at `320×640`, `390×844`, a tablet and a desktop, with touch, a mouse and the keyboard alone.

## Parts

| Part | Rule |
| --- | --- |
| Page title | 28px on phones, up to 36px on a desktop, bold |
| Section title | 18px |
| Text and fields | 16px. Supporting text 14px, and labels in the navigation bar 12px |
| Main button, fields | 48px high on phones, and never below 44px |
| Corners | `--karu-radius` for controls, larger for cards, calculated from it |
| Card | `--karu-surface` with a `--karu-border` line, for one topic |
| State, such as "Active" | A word on a tinted pill. Never color alone |
| Error | Next to its field, with an icon and how to fix it, in `--karu-danger` |
| Needs attention | First on an overview: what happened, since when, and a button to the place that fixes it |
| Long menus | Groups with a title. Records, the site, what is running, and control |

## Which Pages Follow It

| Pages | State |
| --- | --- |
| Tokens and kolam | Done |
| Welcome, login, sign-up and password pages of a new app | Done |
| Home of a new app, with the navigation | Next |
| Admin panel | Planned |
| Teams, monitor, content studio, page builder | Planned |
| Error pages, mails, published pages | Planned |

Change this table in the pull request that moves a page.
