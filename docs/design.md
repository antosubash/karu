# Page Design

This is the foundation for every page that Karu ships: the pages of a new app, the companion packages, error pages and samples. Build new pages on it, and move an old page onto it when you work on that page.

The colors, fonts and do's and don'ts are in the guide [Brand and Theme](../packages/karu/src/karu/docs/theming.md), which app authors read too. Those who want another look for their app find the steps in [Make Your Own Theme](../packages/karu/src/karu/docs/custom-theme.md). This document adds the layout, the navigation and the parts.

![The login, home, admin overview and user list on a phone](images/design-phone.png)

![The user list on a tablet and the admin overview on a desktop](images/design-wide.png)

These pictures are the design, with sample data. They show where the pages are going, not how each page looks today. The [table below](#which-pages-follow-it) says which ones follow it.

## Principles

They say why. When a rule below doesn't cover a case, decide by these, in this order.

1. **Easy to use comes before nice to look at.** Everyone can read it, reach it and undo it: with a thumb, a mouse, a keyboard or a screen reader, in bright sun and in the dark.
2. **The phone comes first.** Write the styles for a phone, then add to them for larger screens. A page that only shrinks is not finished.
3. **The app's brand wins.** Karu ships a good default, not its own identity. An app that sets its accent, corners and logo should look like that app on every page.
4. **One thing stands out.** Each screen has one main thing to do. What needs attention comes before what is only good to know.
5. **Calm by default.** Space, size and order do the work. Color, lines and motion are used where they say something.
6. **No weight for looks.** Fonts of the device, no component package and no shared component stylesheet. Each page has its own small style sheet on the shared tokens.

## Rules

Every new page that Karu ships follows these, and an older page does once it is moved here. A review names the number of a rule that is broken. A page may leave a rule only for a good reason, which its pull request says.

**Color**

1. Take every color from a `--karu-*` token. Never write a color value in a page, a template or a component.
2. Use a token for its job, as the [guide](../packages/karu/src/karu/docs/theming.md#pick-colors-by-their-job) lists them. `--karu-danger` is for errors and deleting, not for a red accent.
3. Text has a contrast of at least 4.5:1, and field borders, icons that say something and focus outlines of at least 3:1, in light and dark mode.
4. Never show a state by color alone. Add a word or an icon.
5. Use `--karu-accent-deep` only for a panel where people arrive, and at most one on a screen.

**Layout**

6. Write base styles for a phone, and use only `min-width` queries, at 640px and 1024px.
7. Nothing makes the page scroll sideways at 320px. Long words wrap, and a wide table or code block scrolls inside its own box.
8. Keep everything clear of the notch and the corners of the screen with `env(safe-area-inset-*)`, also when a phone is held sideways.
9. What is fixed to an edge of the screen never covers the focus, a message or the end of the page.
10. Use start and end, not left and right, so that pages work from right to left.

**Controls and forms**

11. What people tap is at least 44px high, and fields and the main button are 48px on phones.
12. One main button per screen in the accent color. The others are quiet, and deleting is in `--karu-danger`.
13. Each field has a visible label. An error is next to its field, has an icon, says how to fix it and keeps what was typed.
14. Text in fields is 16px or more, or iPhones zoom in.
15. Buttons say what happens, such as "Send the invitation", not "OK".

**Access**

16. Everything works with the keyboard alone, in the order that people see, with a focus outline at least 2px wide.
17. Each page has one `h1` and a `main`. A page with a menu before its `main` starts with a link that skips it. An icon without words has a name for screen readers, and decoration is hidden from them.
18. Nothing moves when `prefers-reduced-motion` is set.

**Words**

19. Write short sentences in plain words, and mark every one of them for translation. Leave room, because other languages are often a third longer.
20. An empty list says what will be there and how to add the first one.

**Before you open the pull request**

21. Look at the page at `320×640`, `390×844`, `844×390`, `820×1180` and `1280×800`, in light and dark mode, and with a long name.
22. Add a browser test with `assert_mobile_first`, and change the [table of pages](#which-pages-follow-it).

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
| Home of a new app, with the navigation | Done |
| Admin panel (`karu-contrib`): navigation, overview, lists and forms | Done, except for details beside a form on a desktop, how long a problem has lasted, and how to add the first record in an empty list |
| Teams, monitor, analytics, content studio, page builder (`karu-contrib`) | Done |
| Error pages, the offline page and the page of a workflow's link | Done |
| Mails | Done. Mail apps know no kolam, so the name of the app is on a band in a deep shade of the accent |
| Published pages, and the public lists and articles of the content module (`karu-contrib`) | Done. The header of a published page shows its links from 768px on, because it has few of them |

Change this table in the pull request that moves a page.
