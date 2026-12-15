// One second of illustrative ASGI time. The client only sees delivered writes.
(() => {
  const motion = window.PlumeMotion;
  if (!motion?.choreograph || window.pounceTraceRegistered) return;
  motion.choreograph("pounce-trace", {
    duration: 1000,
    tracks: [
      {target: "elapsed", frames: [
        {strokeDashoffset: "1"}, {strokeDashoffset: "0"}
      ]},
      {target: "sweep", frames: [
        {transform: "translateX(0px)"}, {transform: "translateX(537.6px)"}
      ]},
      {target: "exposure", at: 0, end: .45, stagger: .25, frames: [
        {opacity: .14}, {opacity: .77, offset: .55}, {opacity: .38}
      ]}
    ],
    setup({root, clock, signal}) {
      const find = selector => root.querySelector(selector);
      const time = find("#elapsed");
      const label = find("#clock");
      const play = find("#play");
      const name = play.querySelector("span");
      const modes = root.querySelectorAll("[data-mode]");
      const first = find("#point1");
      const note = find("#explain");
      // Preserve the original caption and selected mode across history restores.
      note.dataset.stream ??= note.textContent;
      const chunks = ["first", "last"].map((id, i) => ({
        row: find("#" + id), value: find("#" + id + " span"), point: find("#point" + (i+1))
      }));
      let buffered = find('[data-mode="buffer"]').getAttribute("aria-pressed") === "true";
      function write(el, value) {
        if (el.textContent !== value) el.textContent = value;
      }
      function chunk({row, value, point}, arrived, at) {
        if (row.classList.contains("arrived") !== arrived) {
          row.classList.toggle("arrived", arrived);
          point.style.opacity = arrived ? "1" : ".16";
        }
        write(value, arrived ? at : "waiting");
      }
      clock.seek(time.valueAsNumber / 1000);
      clock.subscribe(p => {
        const elapsed = p === 1 ? 1000 : Math.min(999, Math.round(p * 1000));
        const text = (Math.floor(elapsed / 10) / 100).toFixed(2) + " s";
        write(label, text);
        if (time.valueAsNumber !== elapsed) time.value = elapsed;
        const status = p === 1 ? "both received" : buffered ? "both waiting" : "first received";
        const value = elapsed + " milliseconds, " + status;
        if (time.getAttribute("aria-valuetext") !== value) time.setAttribute("aria-valuetext", value);
        chunk(chunks[0], !buffered || p === 1, buffered ? "1.00 s" : "0.00 s");
        chunk(chunks[1], p === 1, "1.00 s");
        write(name, clock.playing ? "Pause" : p > 0 && p < 1 ? "Resume" : "Run trace");
        play.classList.toggle("playing", clock.playing);
      });
      function replay() {
        if (clock.replay) return clock.replay();
        if (!motion.canMove(root)) return clock.seek(1);
        clock.seek(0);
        clock.play();
      }
      time.addEventListener("input", () => clock.seek(time.valueAsNumber / 1000), {signal});
      play.addEventListener("click", () => {
        if (clock.playing) clock.pause();
        else if (clock.paused) clock.resume();
        else if (clock.progress < 1) clock.play();
        else replay();
      }, {signal});
      for (const mode of modes) {
        mode.addEventListener("click", () => {
          buffered = mode.dataset.mode === "buffer";
          modes.forEach(el => el.setAttribute("aria-pressed", String(mode === el)));
          first.setAttribute("cx", buffered ? "588.8" : "51.2");
          first.setAttribute("cy", buffered ? "182" : "200");
          write(note, buffered
            ? "Buffered · The proxy holds “first” until both chunks arrive at one second."
            : note.dataset.stream);
          // Hold a scrubbed instant for a direct A/B comparison.
          if (clock.progress === 1) replay();
          else clock.seek(clock.progress);
        }, {signal});
      }
      find(".controls").hidden = false;
      find(".scrub").hidden = false;
      return () => {
        find(".controls").hidden = true;
        find(".scrub").hidden = true;
      };
    }
  });
  window.pounceTraceRegistered = true;
})();
