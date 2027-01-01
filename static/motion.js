// Motion (motion.dev), mini build: a ~3 KB animate() on top of the Web
// Animations API, so animations run off the main thread and can be
// interrupted. Pure enhancement: if the CDN is unreachable, CSS takes over.
// Used only where motion answers a person's action, plus one entrance on Home.
import { animate } from "https://cdn.jsdelivr.net/npm/motion@12.43.0/mini/+esm";

const reduce = window.matchMedia("(prefers-reduced-motion: reduce)");
const EASE_OUT = [0.23, 1, 0.32, 1]; // Emil Kowalski's strong ease-out

function meter(el, ratio) {
  const to = `scaleX(${ratio})`;
  const from = getComputedStyle(el).transform;
  el.style.transform = to;
  if (reduce.matches) return;
  // Starting from the current computed value lets a new change retarget a
  // running animation instead of jumping.
  animate(el, { transform: [from === "none" ? "scaleX(0)" : from, to] },
          { duration: 0.26, ease: EASE_OUT });
}

window.weeklyMotion = { meter };
document.documentElement.classList.add("motion-ready");

// Home: the week meter fills once when the page opens (only if the module
// arrived quickly, so a slow connection never sees the bar jump back).
if (!reduce.matches && performance.now() < 1500) {
  document.querySelectorAll(".band-meter [data-meter]").forEach((el) => {
    const to = `scaleX(${el.dataset.meter})`;
    animate(el, { transform: ["scaleX(0)", to] }, { duration: 0.45, ease: EASE_OUT });
  });
}
