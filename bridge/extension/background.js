// ThunderView Bridge: tells the bar how many messages in the inboxes are
// unread, with the newest few, whenever that changes; and opens or marks
// read the message the bar asks for. Talks only to the local native host.

const HOST = "kushpaffer_thunderview";
const LIST_LIMIT = 15;   // what the bar shows
const SCAN_LIMIT = 400;  // unread headers looked at to find the newest
const DEBOUNCE_MS = 400;
const HEARTBEAT_MS = 5 * 60 * 1000;
const RETRY_MS = 30 * 1000;
const READ_ALL_LIMIT = 5000; // messages marked read per "mark all read"

let port = null;
let retryTimer = null;
let debounceTimer = null;
let busy = false;
let again = false;

function connect() {
  try {
    port = messenger.runtime.connectNative(HOST);
  } catch (e) {
    port = null;
    scheduleRetry();
    return;
  }
  port.onMessage.addListener(onCommand);
  port.onDisconnect.addListener(() => {
    port = null;
    scheduleRetry();
  });
  refresh();
}

function scheduleRetry() {
  if (retryTimer) return;
  retryTimer = setTimeout(() => { retryTimer = null; connect(); }, RETRY_MS);
}

function schedule() {
  clearTimeout(debounceTimer);
  debounceTimer = setTimeout(refresh, DEBOUNCE_MS);
}

async function inboxes() {
  const folders = await messenger.folders.query({ specialUse: ["inbox"] });
  return folders.filter(f => !f.isUnified && !f.isVirtual && !f.isTag);
}

async function collect() {
  const boxes = await inboxes();
  let unread = 0;
  for (const folder of boxes) {
    try {
      const info = await messenger.folders.getFolderInfo(folder);
      unread += info.unreadMessageCount || 0;
    } catch (e) {
      // A folder that went away mid-refresh just doesn't count.
    }
  }

  let headers = [];
  if (unread > 0 && boxes.length > 0) {
    let listId = null;
    try {
      let page = await messenger.messages.query({
        folderId: boxes.map(f => f.id),
        unread: true,
        messagesPerPage: 100,
      });
      listId = page.id;
      while (true) {
        headers.push(...page.messages);
        if (!page.id || headers.length >= SCAN_LIMIT) break;
        page = await messenger.messages.continueList(page.id);
        listId = page.id;
      }
    } finally {
      // Stopped early or failed: close the list, so Thunderbird drops it.
      if (listId) messenger.messages.abortList(listId).catch(() => {});
    }
  }

  headers.sort((a, b) => new Date(b.date) - new Date(a.date));
  return {
    type: "state",
    unread,
    messages: headers.slice(0, LIST_LIMIT).map(m => ({
      id: m.id,
      subject: m.subject || "",
      author: m.author || "",
      date: new Date(m.date).getTime(),
    })),
  };
}

async function refresh() {
  if (!port) return;
  if (busy) { again = true; return; }
  busy = true;
  try {
    const state = await collect();
    if (port) port.postMessage(state);
  } catch (e) {
    console.error("ThunderView Bridge:", e);
  } finally {
    busy = false;
    if (again) { again = false; schedule(); }
  }
}

// Every unread message in the inboxes, page by page, up to the limit. Only
// one run at a time: a second request while one runs is dropped (it would
// only walk the same list again).
let markingAll = false;

async function markAllRead() {
  if (markingAll) return;
  markingAll = true;
  let listId = null;
  try {
    const boxes = await inboxes();
    if (boxes.length === 0) return;
    let page = await messenger.messages.query({
      folderId: boxes.map(f => f.id),
      unread: true,
      messagesPerPage: 100,
    });
    listId = page.id;
    let done = 0;
    while (true) {
      for (const m of page.messages) {
        if (done >= READ_ALL_LIMIT) break;
        await messenger.messages.update(m.id, { read: true });
        done++;
      }
      if (!page.id || done >= READ_ALL_LIMIT) break;
      page = await messenger.messages.continueList(page.id);
      listId = page.id;
    }
  } finally {
    // Stopped at the limit or an update failed: close the list.
    if (listId) messenger.messages.abortList(listId).catch(() => {});
    markingAll = false;
  }
}

async function onCommand(command) {
  if (!command || typeof command !== "object") return;
  try {
    if (command.cmd === "refresh") {
      schedule();
    } else if (command.cmd === "readall") {
      await markAllRead();
      schedule();
    } else if (Number.isSafeInteger(command.id) && command.id > 0) {
      if (command.cmd === "open") {
        const tab = await messenger.messageDisplay.open({
          messageId: command.id,
          location: "tab",
          active: true,
        });
        if (tab && tab.windowId !== undefined) {
          await messenger.windows.update(tab.windowId, { focused: true }).catch(() => {});
        }
      } else if (command.cmd === "read") {
        await messenger.messages.update(command.id, { read: true });
      }
    }
  } catch (e) {
    console.error("ThunderView Bridge:", e);
  }
}

messenger.messages.onNewMailReceived.addListener(schedule);
messenger.messages.onUpdated.addListener(schedule);
messenger.messages.onDeleted.addListener(schedule);
messenger.messages.onMoved.addListener(schedule);
messenger.folders.onFolderInfoChanged.addListener(schedule);
setInterval(refresh, HEARTBEAT_MS);

connect();
