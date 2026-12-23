"""Regression checks for existing YouTube formats against a Hugo review build."""
import os
from playwright.sync_api import sync_playwright, expect

BASE = os.getenv("PLAYER_URL", "http://127.0.0.1:4173")
API = """window.YT = {Player: function(host, opts) {
  window.options = opts;
  window.player = this;
  this.index = 0;
  this.time = 0;
  this.getDuration = () => opts.playerVars.list || opts.playerVars.playlist ? [40,50][this.index] : 90;
  this.getCurrentTime = () => this.time;
  this.getPlaylistIndex = () => this.index;
  this.playVideo = () => opts.events.onStateChange({target:this,data:1});
  this.seekTo = seconds => { this.time = seconds; };
  this.playVideoAt = i => { this.index = i; this.time = 0; this.playVideo(); };
  setTimeout(() => opts.events.onReady({target:this}), 0);
}}; window.onYouTubeIframeAPIReady();"""


def check(browser, kind, value):
    page = browser.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    timed = kind == "video"
    rows = [{"t": "Intro", "s": 0}, {"t": "End", "s": 40}] if timed else [
        {"t": "Intro", "n": 40}, {"t": "End", "n": 50}]
    listen = {"url": "https://www.youtube.com/", "platform": "youtube",
              "embed": {"type": "youtube", kind: value}, "tracks": rows}
    fixture = [{"name": "Dawnbreed", "slug": "dawnbreed",
                "releases": [{"title": "Sample", "listen": listen}]}]
    page.route("**/admin/archive-test.json", lambda route: route.fulfill(json=fixture))
    page.route("https://www.youtube.com/iframe_api",
               lambda route: route.fulfill(body=API, content_type="application/javascript"))
    assert page.goto(BASE + "/admin/archive-test/", wait_until="domcontentloaded").ok
    page.locator("button[data-play-band]").click()
    page.locator(".sxp-more").click()
    expect(page.locator(".sxp-track")).to_have_text("1/2 Intro")
    expect(page.locator(".sxp-dur")).to_have_text("0:40")
    if kind == "playlist":
        assert page.evaluate("options.playerVars.list") == value
    elif kind == "videos":
        assert page.evaluate("[options.videoId, options.playerVars.playlist]") == value
    else:
        assert page.evaluate("options.videoId") == value
    page.locator(".sxp-rowbtn").last.click()
    expect(page.locator(".sxp-track")).to_have_text("2/2 End")
    expect(page.locator(".sxp-dur")).to_have_text("0:50")
    assert page.evaluate("[player.index, player.time]") == ([0, 40] if timed else [1, 0])
    page.locator(".sxp-tprev").click()
    expect(page.locator(".sxp-track")).to_have_text("1/2 Intro")
    assert not errors, errors
    page.close()
    print("PASS", kind)


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chromium")
        check(browser, "video", "aaaaaaaaaaa")
        check(browser, "videos", ["aaaaaaaaaaa", "bbbbbbbbbbb"])
        check(browser, "playlist", "PLaaaaaaaaaaa")
        browser.close()
