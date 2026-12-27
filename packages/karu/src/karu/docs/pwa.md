# Installable Apps (PWA)

An app with `Options(pwa=PWA())` can be installed on a phone or computer. It opens in its own window with its own icon, and shows a page of its own when there is no connection.

New apps from `karu new` have this already, except `--api` apps, which have no pages. Their layout shows a notice when there is no connection. The install button and the steps for an iPhone are in the layout of a `--jinja` app and on the welcome page of a React app, as the component `InstallApp` for your own pages.

## Add It to an App You Have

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

It writes nothing when the app has no `pwa`, so layouts can always call it. It works beside `head()` and `{{ inertia_head }}`, which write your brand's icons: `pwa_head()` adds only the icons that the brand and `HeadConfig` don't have.

A layout without icon tags of its own, such as a package's, calls `pwa_head(brand=brand)`. It writes that brand's icons too, also when the app has no `pwa`. On a page written in another language than the visitor's, add `language=`, such as `pwa_head(brand=brand, language=page_locale)`. On a [`shareable()`](http-and-routing.md) page, and on one without a session, the tags are the same for everyone, so a cache can keep the page. On a page with a session they also say whose page it is, for the [forms that wait](#forms-that-wait-for-a-connection), and make the response `private`. The layouts of `karu-admin`, `karu-teams`, `karu-pages` and `karu-content` call it already, so their pages need nothing.

Then add the parts people see, if you want them: the buttons and the notice below.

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
<p data-pwa-install-help hidden>
  Open the share menu and choose "Add to Home Screen".
  <button type="button" data-pwa-install-dismiss>Dismiss</button>
</p>
<button type="button" data-pwa-share hidden>Share</button>
<p role="status" data-pwa-offline hidden>You are offline.</p>
```

Put them where nothing moves when they appear, such as the end of the page, or `position: fixed`. Don't let them cover the header, where people log out. New apps have the offline notice after the content (server-rendered) or at the end of the screen (React), and always above [Karu's own notice](#what-people-see). A class that sets `display` shows an element although it is `hidden`, so add `[hidden] { display: none; }` to your CSS. Tailwind has that rule.

`data-pwa-install-help` is for iPhones and iPads, where only people can install an app. A button with `data-pwa-install-dismiss` in it hides it for good on this device. `data-pwa-share` shares the page, or what `data-url`, `data-title` and `data-text` say.

In your own scripts, use `window.karuPwa`. It has a `state` (`installed`, `canInstall`, `installByHand`, `canShare`, `online`), a `change` event, and the methods `install()` and `share()`, which you call from a click, and `dismissInstall()`, after which `installByHand` is `false`. Call `offerInstall()` once if you show an install button of your own. The script of `pwa_head()` can run after your bundle, so don't read `window.karuPwa` when a module loads.

### In React

A new React app has `usePwa()` in `resources/js/hooks/usePwa.ts`. It returns the `state`, `install()` and `dismissInstall()`, and works while the server renders the page. `components/InstallApp.tsx` is the install button, and `components/FlashBanner.tsx` shows the offline notice.

```tsx
const { online, canInstall, install } = usePwa();
```

For an app you have, copy those files and `resources/js/lib/karuPwa.ts` from a new app. Don't put `data-pwa-install` on a React button that calls `install()` itself: Karu would ask twice.

## Forms That Wait for a Connection

Mark a form with `data-pwa-queue`, and it is kept on the device when the server can't be reached. It is sent when the connection is back:

```html
<form method="post" action="/orders" data-pwa-queue="New order">
  {{ csrf_field() }}
  <input name="item" required>
  <button>Order</button>
</form>
```

Give it a label that people know, here "New order". Without one, the title of the page is used.

With a connection, the browser submits the form itself, with your redirect and messages. Karu only asks first whether the server answers and the person is still logged in. If their login is over, the form [stays filled in](#whose-form-it-is), and can be sent after a new one. What is sent is what was in the form at the click, whatever your own script does with the form after that.

New apps have `OncePerSubmission()` in the middleware of their pages. In an app you have, add it to the routes of your forms, after the session and the CSRF check:

```python
from karu.pwa import OncePerSubmission
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken

web = (EncryptCookies(), StartSession(), ValidateCSRFToken(), OncePerSubmission())
```

It is for the case that the connection breaks before the answer arrives. The browser then sends the form again with the same id, and the middleware answers without running your handler a second time. A handler that failed can run again. The ids are in the [cache](integrations-and-io.md), so with more than one process use a cache store that they share.

### What People See

`pwa_head()` also brings a small notice at the end of the screen, on every page that knows its user. (The offline page and [`shareable()`](http-and-routing.md) pages are the same for everyone, so they can't tell.) The notice says that a form is saved on the device, that the session has expired and people have to log in again, that everything is sent, or that something was not accepted. Its button opens a list of the forms that wait or were refused, with what was typed, the reason of a refusal, and buttons to correct, to try again and to delete. You add nothing for this. The notice has the colors and font of your `Brand`, and its texts are in the `karu` domain of your [translations](localization.md).

- `<button type="button" data-pwa-queue-open hidden>Waiting forms</button>` opens the list from your own menu. It shows while there is something in the list. Scripts call `karuPwa.showQueue()`.
- To show a message in your page and not in the notice, add an element with `hidden` and `data-pwa-queue-status`, which is `waiting`, `expired`, `sent`, `refused` or `failed` (a form was neither sent nor saved, because there is no connection or the login is over, and is still filled in). The notice still shows for a refused form and an expired session, because people have to do something then.
- While the notice shows, the CSS property `--karu-pwa-notice` on `<html>` is its height, with a small gap. Use it to keep what you have at the end of the screen clear of it, such as `bottom: calc(1rem + var(--karu-pwa-notice, 0px))`.
- `PWA(form_notice=False)` leaves out the notice and the list. Then show both yourself, with [`karuPwa.queued()`](#from-your-own-scripts), or people take a form for lost and type it again.

All guests of a device count as one user. So when a guest's session is over, the list shows that their form is there, but not what is in it.

"Correct" is there for a form that was refused for what is in it, and not when the answer was 403, 404 or 410. It opens the page of the form, fills in what was typed, and shows the reason. The refused form stays on the device until its correction has taken its place, so nothing is lost when somebody gives up. With a connection, a correction then goes on like any other form: the person gets to the page of your redirect with its message, or sees the new reasons in the form. Karu finds the form in the page by its `action` and its hidden fields, which say what it is about, such as a line of a table. If there is none with the same ones any more, nothing is filled in, and what was typed stays in the list.

### What Stays in the Form

Once it is kept, a form is emptied for the next entry. A form that has text or another choice than the first of a list in its fields when the page opens, such as one that edits a record, keeps what was typed, because emptying it would bring the old values back. Give a form that starts blank but isn't for several entries, such as an answer to one question, `data-pwa-keep`:

```html
<form method="post" action="/checks/7/answer" data-pwa-queue="Brakes" data-pwa-keep>
```

When someone sends such a form again without a change, while it waits, there is no second one. Forms with `data-pwa-queue` for the same address are sent in the order in which they were filled in, also when the last one is sent with a connection.

### What Happens to a Form

| Answer | The form |
| --- | --- |
| Success or a redirect | Is sent, and deleted from the device |
| 422 and other 4xx | Stays in the list with the message, until the person corrects or deletes it |
| No answer, 429 or 5xx | Waits for the next attempt, and the later ones for the same address wait behind it |
| 500 for the fifth time | Is refused, because the app itself fails with it |

Karu sends with `Accept: application/json`, so validation errors and a missing login are answered with 422 and 401. It also sends `X-Karu-Queued: 1`, and `StartSession()` then drops what your handler flashes: nobody sees that answer, so a "Saved." would show later on a page that has nothing to do with it. For a correction, whose page waits for the answer, the header is `awaited`. Then the message stays, and a redirect is answered as a 204 with its address in `X-Karu-Location`. If a middleware of your own turns visitors away, it must also answer such a request with a 4xx, because a redirect counts as success.

Chromium browsers can send in the background. Elsewhere, forms go out when the app is opened, comes to the front or is online again. While a page is open and forms wait, it also asks now and then whether the server is back.

A person has room for 50 forms of up to 1 MB each. A form that has waited can replace what somebody else has saved meanwhile. To refuse it instead, send the [version of the record](database-and-migrations.md#two-requests-at-once) with it. After 7 days, a form is deleted, sent or not. So don't use this for what must not get lost.

### Whose Form It Is

- Each form belongs to the user who was signed in on its page, or to guests. It is sent only while that same user is signed in.
- When a session expires, its forms wait for the next login of the same user. The page they are from has `karuPwa.state.queue.expired` then. When a user **logs out, their forms are deleted**, because the next person at a shared device must not find them. Mark your logout form with `data-pwa-logout`, as `karu new --jinja --auth` and Karu's own packages do. If something is not sent yet, Karu then asks first, and offers to send it. A script that logs out asks with `await window.karuPwa?.confirmLogout?.() ?? true`, which resolves to whether to go on; the `LogoutButton` of a React app with `--auth` does. With `PWA(form_notice=False)` there is no such question.
- The worker asks at `/_karu/pwa/session` who is signed in, below `SESSION_PATH` if you set one. This address uses the `EncryptCookies()` and `StartSession()` of your global middleware or of the first page in `Routes(web=...)` that has a session. While it can't read the visitor's session, forms wait. A page whose `StartSession()` has another store or other settings keeps no forms.
- A visitor whose session has expired, but who has a remember cookie, may be a user. On a page that doesn't check it, a form is not kept but stays filled in, and `failed` shows. Add `via(lambda r: r.app.session_guard.authenticate_request(r)).optional()` to such pages, as `karu new --auth` does.
- Every form is sent with a fresh CSRF token, which belongs to one login. So keep `ValidateCSRFToken()` on these routes, without exceptions.
- This works with logins in the session, from `SessionGuard`. A [`shareable()`](http-and-routing.md) page doesn't know its user, so it keeps no forms.
- The forms are not encrypted on the device. Someone who can use the browser's developer tools there can read them.

A form with a password, a file, or a field for a card number or a one-time code is **never stored**, also when a "show password" button has made a text field of the password. It is submitted as usual. Without a connection it stays on the screen as it is, also with the chosen file, and the notice says so and has a button to try again. When the device is on a network that has no internet, the second try leaves it to the browser.

Karu does the same for your forms without `data-pwa-queue`: it asks the server before a form leaves the page, so nobody loses what they typed to the browser's error page. When the login of the page is over, any form with a `csrf_field()` stays filled in, also one with `data-pwa-queue`. It is not stored, because the person may have logged out in another tab. The notice then has a button to log in in a new tab, and after that "Try again" sends the form with the CSRF token of the new session. A form without anything to fill in, such as "Log out", only says that nothing was done when there is no connection. Karu leaves alone a form whose `submit` event your own script has prevented. With `PWA(form_notice=False)` it lets all of these go to the server, unless the page has a `data-pwa-queue-status="failed"` element. Mark other fields that must not stay on the device with `data-pwa-private`, or the whole form.

### From Your Own Scripts

An Inertia app has forms of its own, so it asks and then queues:

```js
if (await karuPwa.connected()) form.post("/orders");
else await karuPwa.queue({ url: "/orders", data: form.data, label: "New order" });
```

`queue()` takes `url`, `method` (`"POST"`), `data` (an object, which is sent as JSON, or a `FormData`), `label` and `page`. It resolves to the id of the form, and throws an error if the form can't be stored. Don't give it passwords: it can't tell.

You can also send first, and queue when that fails. The server may have handled the form by then, so send an id of your own and give it to `queue()` too. `OncePerSubmission()` then handles the form once:

```js
const id = crypto.randomUUID();
form.post("/orders", {
  headers: { "X-Karu-Submission": id },
  onNetworkError: () => {
    void karuPwa.queue({ id, url: "/orders", data: form.data, label: "New order" });
    return false; // no "networkError" event
  },
});
```

- `karuPwa.queued()` resolves to the forms of this user. Each has `id`, `url`, `method`, `label`, `data`, `created`, and a `state` of `waiting` or `refused`. One from a form in a page also has `fields`, pairs of a label and a text as the person saw them. When its `isOfThisVisit` is false, another guest may have typed it, so don't show its `data`. A refused one also has `status`, `message` and `errors`.
- `karuPwa.discard(id)` deletes one, and `karuPwa.retry(id)` sends a refused one again as it is.
- To let people correct a refused form, give `queue()` the `page` that has your form, such as `"/orders/new"`. The button "Correct" in Karu's list then opens it. Your page asks `await karuPwa.toCorrect()` for the refused form, or `null`, and fills in its `data`. Ask each time the page opens, and give its `id` to `queue()` as `corrects`: the correction then takes its place. When the refused form was sent or deleted meanwhile, `queue()` throws an error with the `name` `"SettledError"` and stores nothing.
- `karuPwa.state.queue` has the numbers `waiting` and `refused`, and says whether the waiting ones need a new login (`expired`), whether all have been sent (`sent`), and whether the last one was neither sent nor stored (`failed`). The `queue` event of `karuPwa` tells about one form, with `id` and `state` in its `detail`. When a page waits for the answer to a correction, `opens` in there is the address that the server redirects to. Otherwise it is `null`.
- To do something else with a form of the page once it is stored, listen to its `karu:queued` event and call `preventDefault()`. Then it isn't emptied.

## Sharing Into the App

An installed app can be in the share menu of the device. This works in Chromium browsers, such as Chrome on Android:

```python
from karu.pwa import PWA, ShareTarget

pwa = PWA(share_target=ShareTarget("/share", files=("image/*", ".pdf")))
```

Add a `GET` route for `/share`. It gets `title`, `text` and `url` in the query, and any of them can be missing. Android often puts a link in `text`. Show a form with these values and store nothing yet: every website can link to this address, so the person must confirm.

Leave out `files` if you only want text and links. With `files`, the page takes what was shared from an input of its form:

```html
<input type="file" name="photos" accept="image/*,.pdf" multiple data-pwa-shared-files>
```

In your own scripts, and in an Inertia app, `await karuPwa.sharedFiles()` returns the `File` objects, or an empty list.

The files don't go to your server by themselves. The device sends them to `/_karu/pwa/share`, which only the service worker answers, so your own forms can post to `/share`. The worker keeps the files on the device and opens the page, and your form then uploads them with its CSRF token. They are deleted from the device once the page has them, when somebody logs out, and after an hour, at the next visit. A page that is loaded again doesn't get them a second time. There is room for 50 MB: newer files take the place of older ones that no page has taken, and when more is shared at once, the page opens without files. Check the type and size on the server as for every [upload](validation-and-security.md): what is in `files` is only a request to the device.

## Push Notifications

Push notifications reach people who have your app closed. New apps don't have them, because they need another package and people have to be asked. These steps add them to an app with a login, such as one from `karu new --auth`:

1. Install the extra: `uv add "karu[push]"`.
2. In `app/bootstrap.py`, change two of the `Options`: add the migration that makes the table of devices, and name the path of step 3. Import `push_subscriptions_migration` from `karu.notification`: An app with a login from `karu new` has `start_url="/dashboard"` in `PWA()`: keep it.

    ```python
    Options(
        migrations=(*MIGRATIONS, push_subscriptions_migration()),
        pwa=PWA(start_url="/dashboard", push="/push-subscriptions"),
    )
    ```

3. In `app/routes/web.py`, add the route that stores and deletes a device to your pages for signed-in users, which are in a group with `Authenticate()`. The `web` routes of an app have the session and `ValidateCSRFToken()` that it needs. Import `push_subscriptions` from `karu.pwa`:

    ```python
    router.singleton("push-subscriptions", push_subscriptions, only=("store", "destroy"))
    ```

4. Put a button in a page of signed-in users, such as `resources/views/pages/dashboard/index.html`. `pwa_head()` in your layout loads the script for it. In a React component, leave out `data-pwa-push` and call the methods below:

    ```html
    <button type="button" data-pwa-push hidden>Notifications</button>
    ```

5. Run `uv run python main.py migrate`.
6. Write a notification, here in `app/notifications/order_shipped.py`, and send it to a user with `await app.notifications.send(user, OrderShipped())`:

    ```python
    from karu.notification import Notification, PushMessage, ShouldQueue


    class OrderShipped(Notification, ShouldQueue):
        def via(self, notifiable: object) -> tuple[str, ...]:
            return ("push",)

        def to_push(self, notifiable: object) -> PushMessage:
            return PushMessage("Order shipped", body="It is on its way", url="/dashboard")
    ```

The app doesn't start when the route, the extra or `APP_KEY` is missing. [Push notifications](integrations-and-io.md#push-notifications) has everything that a message can say.

A click asks the person, and stores the device. The next click turns notifications off again. The button is hidden where push doesn't work, and disabled when the person has blocked it in the browser. A line after the button says in words whether notifications are on, off or blocked, how to allow them again, and when something went wrong. To have it elsewhere, put an empty element with `data-pwa-push-status` and `role="status"` in the page. The button's attribute has the state, for CSS such as `[data-pwa-push="on"]`. When the browser has lost its subscription, Karu makes a new one at the next visit, until the person turns notifications off or logs out.

In your own scripts, use `karuPwa.state.push` (`"unsupported"`, `"off"`, `"on"` or `"blocked"`) and the methods `karuPwa.enablePush()` and `karuPwa.disablePush()`. Call `enablePush()` from a click, because browsers refuse to ask otherwise. It resolves to whether notifications are on, and throws when your server or the push service doesn't answer.

The keys come from `APP_KEY`, so there is nothing to generate. When you change it, keep the old one in `APP_PREVIOUS_KEYS`: the devices stay subscribed, and change to the new key by themselves. Set `APP_URL` to the `https` address of your site, and `MailConfig.from_address` (or the `"mail.from_address"` runtime setting) to an address that somebody reads, because push services want to know whom to ask about a problem.

Addresses of devices are secrets, so they are encrypted in the database and never logged. A user can have 10 devices, and another one takes the place of the one that was stored longest ago.

A **logout** ends the notifications on that device and on every other one that used the same session, and a **new password** ends them on all others. The person's own browser stays on after a new password. When a session just runs out, notifications go on. After you delete or block a user, or change a password in another way than with `app.session_guard` or the password broker, call `await app.push.forget(user)`. Call it after the change is committed, because until then the user can still add a device.

A request to store a device whose login ends meanwhile gets the answer 409, and nothing is stored. `app.push.subscribe()` in a handler of your own raises a `ConflictError` for it.

A click on a notification opens a page of your app and never another site. If a window already shows that page, it comes to the front. Karu takes the number off the app's icon when someone opens the app.

### iPhones and iPads

- Push works from iOS and iPadOS 16.4 on, and only in the **installed** app. In a Safari tab the button stays hidden, so show `data-pwa-install-help` there.
- The buttons of a notification (`actions`) don't show.
- From 18.4 on, Safari shows the notification itself, without the service worker. It uses the app's icon.
- Apple refuses messages of an app without a contact, which is the case with `APP_URL` on `localhost` and no `MailConfig.from_address` of your own.

## Content Security Policy

Karu's default policy needs no change. If you set a stricter one, allow the app itself:

```text
script-src 'self'; worker-src 'self'; manifest-src 'self'; img-src 'self'
```

## Turn It Off

A service worker stays in the browsers of people who visited. To take it away, set `PWA(enabled=False)`: at their next visit it deletes what it stored, also forms that were not sent yet, and removes itself. Remove `pwa=` some weeks later.
