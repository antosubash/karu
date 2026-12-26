# Installable Apps (PWA)

An app with `Options(pwa=PWA())` can be installed on a phone or computer. It opens in its own window with its own icon, and shows a page of its own when there is no connection.

## Turn It On

In `app/bootstrap.py`:

```python
from karu import Options
from karu.pwa import PWA

options = Options(pwa=PWA())
```

Then add `pwa_head()` to the `<head>` of your layout, after the tags of `head()` and in place of your own icon links:

```html
{{ pwa_head() }}
```

It writes nothing when the app has no `pwa`, so shared layouts can always call it. An `--api` app has no pages and doesn't need any of this.

Browsers run the service worker only over `https`, and on `localhost`. To try it on your phone, use a tunnel or a test server with a certificate.

## Describe the App

The name, description, colors and icons come from your `Brand` (see [Brand and Theme](theming.md)). Without icons of your own, Karu draws the first letter of the name on the accent color. Set what you want to change:

```python
from karu.pwa import PWA, AppIcon, Screenshot, Shortcut

pwa = PWA(
    short_name="Orders",
    icons=(
        AppIcon("/static/icon-192.png", "192x192"),
        AppIcon("/static/icon-512.png", "512x512"),
        AppIcon("/static/icon-maskable.png", "512x512", purpose="maskable"),
    ),
    shortcuts=(Shortcut("New order", "/orders/new"),),
    screenshots=(Screenshot("/static/phone.png", "390x844"),),
)
```

- Give the `512x512` and `192x192` icons as PNG. In a `maskable` one, keep the drawing in the middle 80 percent, because Android cuts it to a circle or another shape.
- `name`, `short_name`, `description` and the texts of shortcuts and screenshots are translated. The manifest follows the language of the page.
- `pwa=` also takes a function of the `Config`.

## What Is Kept on the Device

The service worker stores a response only when its `Cache-Control` says that everyone may have it:

| Response | On the device |
| --- | --- |
| `immutable`, such as the files of a Vite build | The last 200 are kept, and not asked for again |
| `public` pages, such as those of a [`shareable()`](http-and-routing.md) route | The last 50 are kept, and shown only when there is no connection |
| `public` pictures, styles, scripts and fonts | The last 100 are kept, for the same use |
| Everything else, and everything with `private`, `no-store`, `no-cache` or `Vary: Cookie` | Never kept |

So **pages of signed-in users are never stored**, and nobody can open them after a logout. Without a connection they show the offline page, at their own address, and open when the connection is back.

Two things follow for your own responses:

- Never mark a page `public` that depends on who asks. That is a mistake with any cache. Karu makes responses that set a cookie `private` by itself.
- To let people read a page without a connection, make its route `shareable()` and give it `Cache-Control: public`.

Pages always come from the network first. A new version of your app is there at the next page load, without an "update" button. For a file that changes under the same address, the copy on the device is only used when there is no connection.

Name files that should be there from the first visit in `precache=("/static/map.svg",)`. To design the offline page yourself, set `offline_view="offline"` and write `resources/views/offline.html`. It is shown to everyone, so it must not use the session or the user. With `{{ pwa_head() }}` in its head and an element with `data-pwa-retry`, it opens the wanted page by itself once the server answers.

## Buttons in Your Pages

Mark elements with these attributes. Give them `hidden`: Karu shows them when the browser can do what they are for. Elements that a script adds later stay hidden, so in a React app use `karuPwa` below.

```html
<button type="button" data-pwa-install hidden>Install the app</button>
<p data-pwa-install-help hidden>Open the share menu and choose "Add to Home Screen".</p>
<button type="button" data-pwa-share hidden>Share</button>
<p role="status" data-pwa-offline hidden>You are offline.</p>
```

`data-pwa-install-help` is for iPhones and iPads, where only people can install an app. `data-pwa-share` shares the page, or what `data-url`, `data-title` and `data-text` say.

In your own scripts, use `window.karuPwa`. It has a `state` (`installed`, `canInstall`, `installByHand`, `canShare`, `online`), a `change` event, and the methods `install()` and `share()`, which you call from a click. Call `offerInstall()` once if you show an install button of your own.

## Content Security Policy

Karu's default policy needs no change. If you set a stricter one, allow the app itself:

```text
script-src 'self'; worker-src 'self'; manifest-src 'self'; img-src 'self'
```

## Turn It Off

A service worker stays in the browsers of people who visited. To take it away, set `PWA(enabled=False)`: at their next visit it deletes what it stored and removes itself. Remove `pwa=` some weeks later.
