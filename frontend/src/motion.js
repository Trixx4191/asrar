// Spring motion in the style of SwiftUI: a response (seconds) and damping
// fraction are turned into a CSS linear() easing plus the time it takes to
// settle. CSS uses them through --spring-* / --dur-* and JavaScript through
// animate(). Both fall back to fades when motion is reduced.
import { flushSync } from "react-dom";

const root = document.documentElement;

export function spring(response, damping) {
  const w0 = (2 * Math.PI) / response;
  const z = damping;
  const x = t => {
    if (z < 1) {
      const wd = w0 * Math.sqrt(1 - z * z);
      return 1 - Math.exp(-z * w0 * t) * (Math.cos(wd * t) + (z / Math.sqrt(1 - z * z)) * Math.sin(wd * t));
    }
    return 1 - Math.exp(-w0 * t) * (1 + w0 * t);
  };
  let end = 0;
  for (let t = 0; t < 4; t += 0.002) if (Math.abs(1 - x(t)) > 0.002) end = t;
  end += 0.002;
  const points = [];
  for (let i = 0; i <= 48; i++) points.push(i === 48 ? 1 : +x((end * i) / 48).toFixed(4));
  return { easing: `linear(${points.join(", ")})`, duration: Math.round(end * 1000) };
}

export const SPRINGS = {
  smooth: spring(0.42, 1),
  snappy: spring(0.32, 0.84),
  bouncy: spring(0.42, 0.72),
};

const HAS_LINEAR = typeof CSS !== "undefined" && CSS.supports("transition-timing-function", "linear(0, 1)");
const FALLBACK = {
  smooth: "cubic-bezier(.2, .9, .25, 1)",
  snappy: "cubic-bezier(.25, 1, .35, 1)",
  bouncy: "cubic-bezier(.3, 1.3, .45, 1)",
};

export function installSprings() {
  if (!HAS_LINEAR) return;
  for (const [name, value] of Object.entries(SPRINGS)) {
    root.style.setProperty(`--spring-${name}`, value.easing);
    root.style.setProperty(`--dur-${name}`, `${value.duration}ms`);
  }
}

export function reduceMotion() {
  const setting = root.dataset.motion;
  if (setting === "reduce") return true;
  return typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
}

// Run a spring animation on an element. With reduced motion only the
// opacity part of the keyframes plays, as a short fade.
export function animate(element, frames, kind = "smooth", options = {}) {
  if (!element?.animate) return null;
  if (reduceMotion()) {
    const fades = frames.map(frame => ({ opacity: "opacity" in frame ? frame.opacity : 1 }));
    return element.animate(fades, { duration: 140, easing: "ease-out", ...options, ...(options.duration > 140 ? { duration: 140 } : {}) });
  }
  const curve = SPRINGS[kind] || SPRINGS.smooth;
  return element.animate(frames, {
    duration: curve.duration,
    easing: HAS_LINEAR ? curve.easing : FALLBACK[kind] || FALLBACK.smooth,
    ...options,
  });
}

// A quick ease-in exit, for things that are going away.
export function animateOut(element, frames, duration = 180) {
  if (!element?.animate) return Promise.resolve();
  const animation = element.animate(frames, { duration: reduceMotion() ? 1 : duration, easing: "ease-in", fill: "forwards" });
  return animation.finished.catch(() => {});
}

// Swap UI state inside a same-document view transition when available.
export function viewTransition(update) {
  if (!document.startViewTransition || reduceMotion()) {
    update();
    return;
  }
  document.startViewTransition(() => { flushSync(update); });
}
