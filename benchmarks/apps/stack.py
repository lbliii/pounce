"""Real Chirp Suspense and Plume routes for the stack profile."""

import asyncio
from pathlib import Path

from chirp import App, AppConfig
from chirp.templating.returns import Suspense
from plume.chirp_plugin import PlumeRoutes

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "stack"
app = App(config=AppConfig(template_dir=FIXTURES, managed_assets="bundle"))


@app.route("/suspense")
async def suspense() -> Suspense:
    async def panel() -> str:
        await asyncio.sleep(0.025)
        return "panel-complete"

    return Suspense("panel.html", panel=panel())


app.mount("/updates", PlumeRoutes(FIXTURES / "updates"))
app.freeze()
