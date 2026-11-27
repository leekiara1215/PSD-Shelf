"use strict";

class SidebarPetAnimation {
  constructor(button, reduceMotion) {
    this.button = button;
    this.body = button.querySelector(".pet-body");
    this.reduceMotion = reduceMotion;
    this.open = false;

    button.addEventListener("click", () => this.react("click"));
    button.addEventListener("animationend", event => {
      if (event.target === this.body) this.clearReaction();
    });
    reduceMotion.addEventListener("change", () => this.clearReaction());
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) this.clearReaction();
    });
    window.addEventListener("pagehide", () => this.clearReaction());
  }

  setOpen(open) {
    this.open = open;
    if (!open) this.clearReaction();
  }

  scanStarted() {
    this.clearReaction();
    this.button.toggleAttribute("data-scanning", true);
  }

  scanFinished(outcome) {
    this.button.removeAttribute("data-scanning");
    this.react(outcome);
  }

  react(name) {
    if (!this.open || document.hidden || this.reduceMotion.matches) return;
    this.button.dataset.reaction = name;
  }

  clearReaction() {
    this.button.removeAttribute("data-reaction");
  }
}
