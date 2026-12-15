# Stride for Pounce

Stride uses the Furatena Docs layout with the Lagoon reader. Keep `skin: lagoon` in `site/docs.yaml` so the current guide and other sections share one desktop sidebar. The motion study keeps its dark background. The guides, search and installation example honor the reader’s appearance setting.

The homepage script replays the one-second pause in the ASGI example. Streaming shows each write as it arrives. Buffered shows both together at the end. These times are simulated. No server starts and no timing data is collected. With scripts disabled, the completed streaming trace and the example remain readable.

The illustration lives in `templates/partials/motion_study.html`. If the pause in `site/content/_index.md` changes, update the time scale, accessible description, animation and replay together.

Use the Furatena version pinned in the Pages workflow. From the repository root, run `fura --app-root site serve`. Try both modes and replay, then check reduced motion, search and both reader modes. For the deployed path, export with `--base-path /pounce` and run `site/verify_pages.py` as in the workflow.

## Product and use-case pages

Edit the walkthroughs under `site/content/product/` and `site/content/use-cases/`. The two navigation groups in `site/docs.yaml` feed the menus, homepage and related links. Register new slugs in the same file’s view overrides, add the guide link in `templates/partials/story_actions.html` and include the route in `site/verify_pages.py`.

The menu uses native disclosures. Check keyboard focus, Escape, touch links and the no-script fallback on the homepage, a walkthrough and a docs page. The homepage comparison is illustrative and works with native radio controls.
