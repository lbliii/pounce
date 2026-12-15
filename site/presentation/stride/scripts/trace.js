// Replay the two ASGI writes in the guide. Times are illustrative, never measured.
(() => {
  const chart = document.querySelector(".stride-home figure");
  const controls = chart?.querySelector(".controls");
  if (!controls?.hidden) return;

  const clock = chart.querySelector("#clock");
  const play = chart.querySelector("#play");
  const modes = chart.querySelectorAll("[data-mode]");
  const first = chart.querySelector("#point1");
  const note = chart.querySelector("#explain");
  const direct = note.textContent;
  let buffered = false;
  let running = false;

  function chunk(id, point, time) {
    const row = chart.querySelector(id);
    row.querySelector("span").textContent = time ?? "waiting";
    row.classList.toggle("arrived", time !== null);
    chart.querySelector(point).style.opacity = time === null ? "0" : "1";
  }

  function run() {
    if (running) return;
    running = true;
    controls
      .querySelectorAll("button")
      .forEach((b) => b.setAttribute("aria-disabled", "true"));
    play.querySelector("span").textContent = "Running…";
    first.setAttribute("cx", buffered ? "588.8" : "51.2");
    first.setAttribute("cy", buffered ? "186" : "200");
    chunk("#first", "#point1", buffered ? null : "0.00 s");
    chunk("#last", "#point2", null);
    note.textContent = buffered
      ? "Buffered · The proxy is holding the first chunk."
      : "Streaming · The first chunk has arrived.";
    chart.classList.add("stream");
    const start = performance.now();
    function tick() {
      const elapsed = Math.min(1, (performance.now() - start) / 1000);
      clock.textContent = elapsed.toFixed(2) + " s";
      if (elapsed < 1) {
        requestAnimationFrame(tick);
        return;
      }
      if (buffered) chunk("#first", "#point1", "1.00 s");
      chunk("#last", "#point2", "1.00 s");
      chart.classList.remove("stream");
      note.textContent = buffered
        ? "Buffered · Both chunks reach the client together after one second."
        : direct;
      controls
        .querySelectorAll("button")
        .forEach((b) => b.removeAttribute("aria-disabled"));
      play.querySelector("span").textContent = "Run trace";
      running = false;
    }
    tick();
  }
  play.addEventListener("click", run);
  modes.forEach((button) =>
    button.addEventListener("click", () => {
      if (running) return;
      buffered = button.dataset.mode === "buffer";
      modes.forEach((mode) =>
        mode.setAttribute("aria-pressed", String(mode === button)),
      );
      run();
    }),
  );
  controls.hidden = false;
})();
