/* Local evaluator. Set the lobby before the trial and read the official export at results. */
(() => {
  const script = document.currentScript;
  const { trial, case: game, title } = script.dataset;
  const endpoint = new URL(script.src).pathname;
  const cups = game === "a1";
  const start = cups ? "#btnStart" : "#start";
  const result = cups ? "#results.show #rDownload" : ".result #download";
  let started, reported = false;

  const $ = (selector) => {
    const node = document.querySelector(selector);
    if (!node) throw new Error(`Arena selector missing: ${selector}`);
    return node;
  };
  const click = (selector) => $(selector).click();
  const send = (data) => fetch(`${endpoint}/${trial}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
  const fail = (error) => send({ kind: "error", message: String(error) });

  function sharePageAudio() {
    // Tap the same mix that reaches the speakers, after the lobby's mute/volume.
    // No microphone, screen recording, game state, or other tab is read here.
    const connect = AudioNode.prototype.connect;
    const taps = new WeakMap();
    let sending = false;
    AudioNode.prototype.connect = function (destination, ...ports) {
      const actual = connect.call(this, destination, ...ports);
      const context = this.context;
      if (started === undefined || destination !== context.destination) return actual;
      if (!taps.has(context)) {
        const offset = performance.now() - started - context.currentTime * 1000;
        taps.set(context, context.audioWorklet.addModule(`${endpoint}/pcm.js`).then(() => {
          const tap = new AudioWorkletNode(context, "arena-page-pcm", {
            channelCount: 1, channelCountMode: "explicit",
          });
          // The worklet leaves its output silent and mirrors the mix to Python.
          connect.call(tap, context.destination);
          tap.onprocessorerror = () => fail("Arena audio processor stopped");
          tap.port.onmessage = async ({ data: { ms, pcm } }) => {
            if (sending || reported) return;
            sending = true;
            try {
              await fetch(`${endpoint}/${trial}/pcm`, {
                method: "POST", body: pcm,
                headers: { "X-Arena-Audio-End-Ms": String(Math.round(offset + ms)) },
              });
            } catch {
              // The benchmark may already have closed the loopback receiver.
            } finally {
              sending = false;
            }
          };
          return tap;
        }));
      }
      taps.get(context).then((tap) => connect.call(this, tap, ports[0] ?? 0)).catch(fail);
      return actual;
    };
  }

  function prepare() {
    if (cups) {
      click("#btnSettings");
      click('#segPlayer [data-v="agent"]');
      click('#modes [data-v="ladder"]');
      click('#segSeed [data-v="official"]');
      click("#btnCloseSettings");
    } else {
      click("#choose");
      click('#role [data-value="agent"]');
      click('#mode [data-value="ladder"]');
      click('#level [data-value="1"]');
      click('#seedMode [data-value="official"]');
      document.querySelector('#edition [data-value="advanced"]')?.click();
      click("#save");
    }
    click("#agentGuide");
    const prompt = $("#prompt").value;
    click(cups ? "#guideClose" : "#close");
    return prompt;
  }

  async function captureReport(button) {
    // Arena creates a JSON Blob when Save log is clicked. Capture that export
    // without invoking Safari's download UI or changing the scoring code.
    const normalClick = HTMLAnchorElement.prototype.click;
    const normalCreate = URL.createObjectURL;
    const exports = new Map();
    let score;
    try {
      URL.createObjectURL = (blob) => {
        const url = normalCreate.call(URL, blob);
        exports.set(url, blob);
        return url;
      };
      HTMLAnchorElement.prototype.click = function () {
        if (this.download.startsWith("SkyDive-Arena-") && exports.has(this.href)) {
          score = exports.get(this.href);
          return;
        }
        return normalClick.call(this);
      };
      button.click();
    } finally {
      HTMLAnchorElement.prototype.click = normalClick;
      URL.createObjectURL = normalCreate;
    }
    if (!score) throw new Error("Arena returned no JSON export");
    const game_ms = Math.round(performance.now() - started);
    await send({ kind: "report", game_ms, report: JSON.parse(await score.text()) });
  }

  function keepTitle() {
    if (document.title !== title) document.title = title;
  }

  async function next() {
    try {
      const response = await fetch(`${endpoint}/next`, { cache: "no-store" });
      if (!response.ok) return;
      const url = await response.json();
      if (new URL(url).searchParams.get("pawlive") !== trial) {
        location.replace(url);
        return;
      }
      setTimeout(next, 600);
    } catch {
      // The evaluator shut down. Leave the last board on screen.
    }
  }

  try {
    if (script.dataset.audio) sharePageAudio();
    const prompt = prepare();
    keepTitle();
    new MutationObserver(keepTitle).observe(document.head, {
      childList: true, subtree: true, characterData: true,
    });
    document.addEventListener("click", (event) => {
      if (event.target.closest(start) && started === undefined) {
        started = performance.now();
        send({ kind: "started" }).catch(() => {});
      }
    }, true);
    new MutationObserver(() => {
      const button = document.querySelector(result);
      if (started !== undefined && button && !reported) {
        reported = true;
        captureReport(button).catch(fail);
      }
    }).observe(document.body, { childList: true, subtree: true, attributes: true });
    send({ kind: "ready", prompt }).catch(fail);
    next();
  } catch (error) {
    fail(error);
  }
})();
