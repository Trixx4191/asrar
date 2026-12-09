import { Component, createRef } from "react";
import { animate } from "../../motion";

// A navigation stack with iOS push and pop. When pageKey changes, a copy of
// the outgoing page's DOM is taken just before React replaces it, then the
// copy and the new page animate together: forward slides the new page in
// from the right over a dimmed, parallaxed old page; back does the reverse;
// fade cross-fades. The copy is inert and removed when the animation ends.
export default class NavStack extends Component {
  container = createRef();

  getSnapshotBeforeUpdate(previous) {
    if (previous.pageKey === this.props.pageKey) return null;
    const page = this.currentPage();
    if (!page) return null;
    return { ghost: page.cloneNode(true), scrolls: [...page.querySelectorAll(".scroll")].map(element => element.scrollTop) };
  }

  componentDidUpdate(_previous, _state, snapshot) {
    if (!snapshot) return;
    const container = this.container.current;
    const page = this.currentPage();
    if (!container || !page) return;
    for (const old of container.querySelectorAll(":scope > .nav-ghost")) old.remove();
    const { ghost, scrolls } = snapshot;
    ghost.classList.add("nav-ghost");
    ghost.setAttribute("aria-hidden", "true");
    ghost.inert = true;
    ghost.removeAttribute("id");
    container.appendChild(ghost);
    ghost.querySelectorAll(".scroll").forEach((element, index) => { element.scrollTop = scrolls[index] || 0; });

    const cleanup = () => { ghost.remove(); page.style.zIndex = ""; };
    const direction = this.props.direction || "fade";
    if (direction === "fade") {
      ghost.style.zIndex = 2;
      const out = ghost.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 150, easing: "ease-out", fill: "forwards" });
      animate(page, [{ opacity: 0, transform: "translateY(6px)" }, { opacity: 1, transform: "none" }], "smooth");
      out.onfinish = cleanup;
      out.oncancel = cleanup;
      return;
    }
    const width = container.clientWidth;
    const forward = direction === "forward";
    const top = forward ? page : ghost;
    const under = forward ? ghost : page;
    const dim = document.documentElement.dataset.bg === "wallpaper" ? 0 : 0.55;
    const shadow = "-14px 0 34px rgba(0, 0, 0, .16)";
    top.style.zIndex = 2;
    under.style.zIndex = 1;
    const slide = animate(top, forward
      ? [{ transform: `translateX(${width}px)`, boxShadow: shadow }, { transform: "translateX(0)", boxShadow: shadow }]
      : [{ transform: "translateX(0)", boxShadow: shadow }, { transform: `translateX(${width}px)`, boxShadow: shadow }],
    "smooth", { fill: forward ? "none" : "forwards" });
    animate(under, forward
      ? [{ transform: "translateX(0)", opacity: 1 }, { transform: `translateX(${-width * 0.3}px)`, opacity: dim }]
      : [{ transform: `translateX(${-width * 0.3}px)`, opacity: dim }, { transform: "translateX(0)", opacity: 1 }],
    "smooth", { fill: forward ? "forwards" : "none" });
    if (slide) { slide.onfinish = cleanup; slide.oncancel = cleanup; } else cleanup();
  }

  currentPage() {
    return this.container.current?.querySelector(":scope > .nav-page:not(.nav-ghost)") || null;
  }

  render() {
    const { pageKey, className = "", children } = this.props;
    return (
      <div ref={this.container} className={`nav-stack ${className}`.trim()}>
        <div key={pageKey} className="nav-page">{children}</div>
      </div>
    );
  }
}
