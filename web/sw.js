/* Runs in the background of a guest's phone and shows what push.py sends. */
addEventListener('install', () => skipWaiting());
addEventListener('activate', e => e.waitUntil(clients.claim()));
addEventListener('push', e => {
  const { title, body, icon, url } = e.data.json();
  // The same tag replaces the message before, so there is never more than one.
  e.waitUntil(registration.showNotification(title, { body, icon, tag: 'song', renotify: true, vibrate: [120, 60, 120], data: url }));
});
addEventListener('notificationclick', e => {
  e.notification.close();
  e.waitUntil((async () => {
    const open = (await clients.matchAll({ type: 'window', includeUncontrolled: true })).find(c => new URL(c.url).pathname.startsWith(e.notification.data));
    return open ? open.focus() : clients.openWindow(e.notification.data);
  })());
});
