// boot.js: the app's boot sequence. NeBuLA draws the entity (rims, voids, eyes, then its idle loop); this
// file only keeps the clock and says when to leave: after the boot has played and the server has answered.
// A click or a key skips it, and it is not shown at all to someone who asked for less motion.
(() => {
  const overlay = document.getElementById("boot");
  const canvas = document.getElementById("boot-face");
  const line = document.getElementById("boot-line");
  const FADE_MS = 400;                       // matches the transition in page.css
  const LONGEST_MS = 8000;                   // the page is never held longer than this, answer or not
  let answered = false;
  let gone = false;

  /** Fade out and take the overlay off the page. Safe to call twice. */
  function leave() {
    if (gone) return;
    gone = true;
    overlay.classList.add("is-leaving");
    setTimeout(() => overlay.remove(), FADE_MS);
  }

  // app.js calls this when /api/state has answered
  window.rabbleBoot = {
    ready() {
      answered = true;
    },
  };

  if (!window.Face || matchMedia("(prefers-reduced-motion: reduce)").matches) {
    overlay.remove();
    return;
  }
  overlay.addEventListener("click", leave);
  addEventListener("keydown", leave, { once: true });
  setTimeout(leave, LONGEST_MS);

  const face = Face.createEntityFace();
  const context = canvas.getContext("2d");
  const size = { width: canvas.clientWidth, height: canvas.clientHeight };     // CSS px
  canvas.width = size.width * devicePixelRatio;
  canvas.height = size.height * devicePixelRatio;
  let start = null;

  /** One frame. `now` is the browser's clock in ms; the face counts in seconds. */
  function frame(now) {
    if (gone) return;
    start ??= now;
    const seconds = (now - start) / 1000;
    context.setTransform(devicePixelRatio, 0, 0, devicePixelRatio, 0, 0);
    context.clearRect(0, 0, size.width, size.height);
    if (seconds < Face.FACE_BOOT.end) {
      face.drawBoot(context, seconds, size);
    } else {
      // u runs 0..1 over one idle loop, which closes on itself
      face.drawLoop(context, ((seconds - Face.FACE_BOOT.end) / Face.FACE_LOOP) % 1, size);
      if (answered) {
        line.textContent = "RaBbLE is awake.";
        leave();
        return;
      }
    }
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
})();
