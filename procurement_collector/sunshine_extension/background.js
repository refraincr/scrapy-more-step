importScripts("session.js");

let listingTab;
chrome.runtime.onMessage.addListener((snapshot, sender, reply) => {
    if (sender.frameId !== 0 || !sender.tab) return;
    listingTab ??= sender.tab.id;
    if (sender.tab.id !== listingTab) return;

    fetch(session.endpoint, {
        method: "POST",
        headers: {"Content-Type": "application/json", "Authorization": `Bearer ${session.token}`},
        body: JSON.stringify(snapshot),
        signal: AbortSignal.timeout(2000),
    }).then(response => response.ok ? response.json() : null)
        .then(reply, () => reply(null));
    return true;
});
