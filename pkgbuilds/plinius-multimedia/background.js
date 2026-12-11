// Multimedia: plays a video from a web page in the media player (Muga), full screen and
// with the hardware decoder, instead of in the page. Three ways in: a long press on a link to a
// video, a long press on a video in a page (context menu), and the button in the address bar on
// a video page. The native host multimedia-host (package plinius-multimedia) starts the player
// with the link; the player finds the streams behind it (yt-dlp).
"use strict";

const HOST = "de.cais.multimedia";
const MENU_LINK = "multimedia-link";
const MENU_VIDEO = "multimedia-video";
// Pages of one video on sites people watch videos on
const SITE_PATTERNS = [
  "*://www.youtube.com/watch*", "*://m.youtube.com/watch*", "*://youtube.com/watch*",
  "*://music.youtube.com/watch*", "*://www.youtube.com/shorts/*", "*://m.youtube.com/shorts/*",
  "*://www.youtube.com/live/*", "*://m.youtube.com/live/*", "*://youtu.be/*",
  "*://vimeo.com/*", "*://www.dailymotion.com/video/*", "*://www.twitch.tv/videos/*",
  "*://www.ardmediathek.de/video/*", "*://www.zdf.de/*", "*://www.arte.tv/*/videos/*",
  "*://www.ted.com/talks/*",
];
// Video files and stream playlists, wherever they are
const FILE_PATTERNS = ["mp4", "m4v", "webm", "mkv", "mov", "ogv", "m3u8", "mpd"].map(
  (ext) => `*://*/*.${ext}`);
const LINK_PATTERNS = SITE_PATTERNS.concat(FILE_PATTERNS);
// The player takes links up to this length, as the host does
const MAX_URL = 4096;

function msg(key, ...subs) {
  return browser.i18n.getMessage(key, subs);
}

// A link the player can be given: http(s), not too long, no spaces or control characters
function isWebUrl(text) {
  if (typeof text !== "string" || text.length === 0 || text.length > MAX_URL) {
    return false;
  }
  if (/[\u0000- ]/.test(text)) {
    return false;
  }
  let url;
  try {
    url = new URL(text);
  } catch (e) {
    return false;
  }
  return (url.protocol === "https:" || url.protocol === "http:") && url.hostname !== "";
}

// What to play for a long press on a video: the file itself when the page names one, the page
// otherwise (a stream the page assembles, blob:, has no address of its own; yt-dlp finds it)
function videoTarget(info, tab) {
  if (isWebUrl(info.srcUrl)) {
    return info.srcUrl;
  }
  return info.pageUrl || (tab && tab.url);
}

// The host's answer, null when it is not installed or failed
async function ask(request) {
  try {
    return await browser.runtime.sendNativeMessage(HOST, request);
  } catch (e) {
    return null;
  }
}

async function createMenus() {
  await browser.menus.removeAll();
  browser.menus.create({
    id: MENU_LINK, title: msg("openInPlayer"), contexts: ["link"], targetUrlPatterns: LINK_PATTERNS,
  });
  browser.menus.create({ id: MENU_VIDEO, title: msg("openInPlayer"), contexts: ["video"] });
}

function notify(text) {
  return browser.notifications.create({
    type: "basic", iconUrl: "multimedia.svg", title: msg("name"), message: text,
  });
}

// The video in the page stops once the player has it, so the sound does not play twice
function pauseAll() {
  for (const video of document.querySelectorAll("video")) {
    video.pause();
  }
}

async function pauseVideos(tab) {
  if (!tab || tab.id === undefined || tab.id < 0) {
    return;
  }
  try {
    await browser.scripting.executeScript({ target: { tabId: tab.id }, func: pauseAll });
  } catch (e) {
    // A page the add-on may not touch: the video keeps playing there
  }
}

function errorText(reply) {
  switch (reply.error) {
    case "no-player":
      return msg("noPlayer");
    case "bad-url":
      return msg("notALink");
    default:
      return msg("failed", reply.detail || msg("unknownError"));
  }
}

async function play(url, tab) {
  if (!isWebUrl(url)) {
    await notify(msg("notALink"));
    return;
  }
  const reply = await ask({ action: "play", url });
  if (!reply) {
    await notify(msg("noHost"));
    return;
  }
  if (reply.result === "started") {
    await pauseVideos(tab);
    return;
  }
  await notify(errorText(reply));
}

function onMenuClicked(info, tab) {
  if (info.menuItemId === MENU_LINK) {
    return play(info.linkUrl, tab);
  }
  if (info.menuItemId === MENU_VIDEO) {
    return play(videoTarget(info, tab), tab);
  }
  return undefined;
}

function onPageAction(tab) {
  return play(tab.url, tab);
}

browser.runtime.onInstalled.addListener(createMenus);
browser.runtime.onStartup.addListener(createMenus);
browser.menus.onClicked.addListener(onMenuClicked);
browser.pageAction.onClicked.addListener(onPageAction);
