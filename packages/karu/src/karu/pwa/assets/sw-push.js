/* Push notifications in Karu's service worker, which this text is added to when they are on.
 *
 * Messages are Declarative Web Push. Safari 18.4 and later show them without a worker, so this
 * part is for the other browsers. */

/** `url` if it is a page of this app, and otherwise the start page. */
function ownPage(url) {
  try {
    const { origin, href } = new URL(url || "/", self.location.origin);
    if (origin === self.location.origin) return href;
  } catch {
    // Not an address.
  }
  return `${self.location.origin}/`;
}

function readMessage(event) {
  try {
    return event.data.json() || {};
  } catch {
    return {}; // a browser must show something for each message
  }
}

async function setBadge(count) {
  try {
    await self.navigator.setAppBadge?.(count);
  } catch {
    // This browser has badges only for installed apps.
  }
}

self.addEventListener("push", (event) => {
  const message = readMessage(event);
  const { title, body, tag, icon, navigate, actions = [] } = message.notification || {};
  const shown = self.registration.showNotification(title || karu.push.name, {
    body,
    tag,
    icon: icon || karu.push.icon,
    badge: karu.push.badge, // Android's small picture in the status bar, not the number
    actions: actions.map(({ action, title }) => ({ action, title })),
    data: { navigate, actions },
  });
  const count = Number.parseInt(message.app_badge, 10);
  event.waitUntil(Promise.all([shown, count >= 0 && setBadge(count)]));
});

async function open(url) {
  const windows = await clients.matchAll({ type: "window", includeUncontrolled: true });
  // A window on another page stays as it is: someone may be writing there.
  const there = windows.find((client) => client.url === url);
  return there ? there.focus() : clients.openWindow(url);
}

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const { navigate, actions = [] } = event.notification.data || {};
  const pressed = event.action && actions.find(({ action }) => action === event.action);
  event.waitUntil(open(ownPage((pressed || { navigate }).navigate)));
});
