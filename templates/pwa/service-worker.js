// Runs in the background, separately from the pages. Its only job: show our own
// offline page when there is no connection. It never stores your lists, because an
// old copy could be wrong, or be seen by the next person using the same phone.

// Change the number whenever offline.html changes, so browsers fetch the new one.
const CACHE = "task-force-offline-v1";
const OFFLINE_URL = "{% url 'offline' %}";

// First visit: keep a copy of the offline page.
self.addEventListener("install", (event) => {
    event.waitUntil(
        caches.open(CACHE).then((cache) => cache.add(new Request(OFFLINE_URL, { cache: "reload" })))
    );
    self.skipWaiting();
});

// New version: delete the copies kept by older ones.
self.addEventListener("activate", (event) => {
    event.waitUntil(
        caches.keys().then((names) => Promise.all(
            names.filter((name) => name !== CACHE).map((name) => caches.delete(name))
        ))
    );
});

// Only page loads are handled. Everything else goes to the network as usual.
self.addEventListener("fetch", (event) => {
    if (event.request.mode !== "navigate") return;
    event.respondWith(fetch(event.request).catch(() => caches.match(OFFLINE_URL)));
});

