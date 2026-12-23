"""Run against the local site. Set SPETTRO_LIVE=1 for real YouTube."""
import os
import time
from playwright.sync_api import sync_playwright, expect

BASE = os.getenv("PLAYER_URL", "http://127.0.0.1:4173")
LIVE = os.getenv("SPETTRO_LIVE") == "1"
MOCK = """window.YT = {Player: function(host, opts) {
  window.player = this;
  this.time = opts.playerVars.start || 0;
  this.video = opts.videoId;
  this.getDuration = () => 790; // stale duration from Demo
  this.getCurrentTime = () => this.time;
  this.getPlayerState = () => 1;
  this.playVideo = () => opts.events.onStateChange({target:this,data:1});
  this.seekTo = seconds => { this.time = seconds; };
  this.loadVideoById = id => {
    this.video = id.videoId || id;
    this.time = id.startSeconds || 0;
    this.playVideo();
  };
  this.fail = () => opts.events.onError({target:this,data:5});
  this.finish = () => opts.events.onStateChange({target:this,data:0});
  setTimeout(() => opts.events.onReady({target:this}), 0);
}}; window.onYouTubeIframeAPIReady();"""


def check(browser, path):
    page = browser.new_page(viewport={"width": 1340, "height": 920})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/livereload.js*", lambda route: route.abort())
    if LIVE:
        page.add_init_script("""addEventListener('message', e => {
          if (e.origin !== 'https://www.youtube-nocookie.com') return;
          let m; try { m=JSON.parse(e.data); } catch { return; }
          const video = m.info?.videoData?.video_id;
          if (video) document.documentElement.dataset.video = video;
        });""")
    else:
        page.route("https://www.youtube.com/iframe_api",
                   lambda route: route.fulfill(body=MOCK, content_type="application/javascript"))
    assert page.goto(BASE + path, wait_until="domcontentloaded").ok

    def playing(name, duration, video):
        deadline = time.monotonic() + (30 if LIVE else 8)
        while time.monotonic() < deadline:
            state = page.evaluate("""() => {
              const get = selector => document.querySelector(selector).textContent;
              return [get('.sxp-track'), get('.sxp-cur'), document.querySelector('.sxp').dataset.sxpState,
                      document.documentElement.dataset.video || window.player?.video];
            }""")
            if name in state[0] and state[2:] == ["playing", video] and (not LIVE or state[1] != "0:00"):
                break
            page.wait_for_timeout(150)
        else:
            raise AssertionError((name, state, errors))
        expect(page.locator(".sxp-dur")).to_have_text(duration)
        expect(page.locator(".sxp-on .sxp-rt")).to_contain_text("/ " + duration)
        expect(page.locator(".sxp")).to_have_attribute("data-sxp-state", "playing")
        if LIVE:
            expect(page.locator("html")).to_have_attribute("data-video", video)
            expect(page.locator(".sxp-cur")).not_to_have_text("0:00")
        else:
            assert page.evaluate("player.video") == video
        print(path, name, duration, flush=True)

    def play(title):
        page.locator("li.rec").filter(has=page.get_by_text(title, exact=True)).get_by_role(
            "button", name="play " + title).click()

    if "le-ceneri" in path:
        play("Demo")
        expect(page.locator(".sxp-dur")).to_have_text("2:13")
    play("Spettro")
    page.locator(".sxp-more").click()
    expect(page.locator(".sxp-sideh")).to_have_text(["SL-27", "Wasted Land", "Le Ceneri", "Caligola"])
    expect(page.locator("button.sxp-rowbtn")).to_have_count(11)
    links = page.locator("a.sxp-rowbtn")
    expect(links).to_have_count(20)
    expect(links.nth(1)).to_have_attribute("href", "https://www.youtube.com/watch?v=xKGheHAp0bc&t=28s")
    expect(links.last).to_have_attribute("href", "https://www.youtube.com/watch?v=NLHJgEtaIig&t=546s")
    wasted, ceneri = "jC_Z9AJOuA4", "GXhTvkBHz3s"
    playing("Wasted Land - Intro", "1:09", wasted)
    expect(page.locator(".sxp-track")).to_contain_text("13/31")
    expect(page.locator(".sxp-on")).to_be_in_viewport()
    if LIVE:
        page.locator("button.sxp-rowbtn").filter(has_text="Le Ceneri - Sessioni Di Trapanazione Mentale #1").click()
        playing("Le Ceneri - Sessioni", "2:01", ceneri)
        page.locator("button.sxp-rowbtn").filter(has_text="Wasted Land - Intro").click()
        playing("Wasted Land - Intro", "1:09", wasted)
    page.locator("button.sxp-rowbtn").filter(has_text="Stasi").click()
    if LIVE:
        expect(page.locator(".sxp-msg a")).to_have_attribute("href", "https://www.youtube.com/watch?v=GXhTvkBHz3s&t=220s")
        deadline = time.monotonic() + 50
        while time.monotonic() < deadline:
            status = page.locator(".sxp").get_attribute("data-sxp-state")
            if status in ("playing", "error"):
                break
            page.wait_for_timeout(200)
        if status == "error":
            expect(page.locator(".sxp-msg a")).to_have_attribute("href", "https://www.youtube.com/watch?v=GXhTvkBHz3s&t=220s")
            print(path, "YouTube declined timed playback. Verified timestamp fallback only.", flush=True)
            page.locator("button.sxp-rowbtn").filter(has_text="Wasted Land - Intro").click()
            playing("Wasted Land - Intro", "1:09", wasted)
            expect(page.locator(".sxp-msg")).to_be_hidden()
            assert not errors, errors
            page.close()
            return False
    playing("Le Ceneri - Stasi", "2:19", ceneri)
    if not LIVE:
        page.locator(".sxp-range").evaluate("""e => {
          e.value='12'; e.dispatchEvent(new Event('input')); e.dispatchEvent(new Event('change'));
        }""")
        assert page.evaluate("player.time") == 232
        page.evaluate("player.fail()")
        expect(page.locator(".sxp-msg a")).to_have_attribute("href", "https://www.youtube.com/watch?v=GXhTvkBHz3s&t=220s")
    page.locator("button.sxp-rowbtn").filter(has_text="Wasted Land - Outro").click()
    playing("Wasted Land - Outro", "0:19", wasted)
    if not LIVE:
        page.evaluate("player.finish()")
        playing("Le Ceneri - Sessioni", "2:01", ceneri)
        page.locator(".sxp-tprev").click()
        playing("Wasted Land - Outro", "0:19", wasted)
        page.locator(".sxp-tnext").click()
        playing("Le Ceneri - Sessioni", "2:01", ceneri)
    assert not errors, errors
    page.close()
    return True


if __name__ == "__main__":
    expect.set_options(timeout=22000 if LIVE else 5000)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chromium")
        paths = ["/bands/sl-27/", "/bands/le-ceneri/"]
        failed = [path for path in paths if not check(browser, path)]
        browser.close()
        assert not failed, f"Timed playback failed on {failed}. Timestamp links and recovery passed."
